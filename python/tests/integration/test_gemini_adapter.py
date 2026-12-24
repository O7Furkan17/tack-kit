"""GeminiChat against a scripted Gemini API server."""

import asyncio
import json
import ssl
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import google.auth.exceptions
import httpx2
import pytest

from adapter_harness import Body, Emitter, run, turn
from tack_kit.adapters import GeminiChat
from tack_kit.turns import HistoryItem, TurnError, TurnInput


def chunk(*parts: dict[str, Any], finish: str | None = None, **more: Any) -> bytes:
    candidate: dict[str, Any] = {
        "index": 0,
        "content": {"role": "model", "parts": list(parts)},
    }
    if finish:
        candidate["finishReason"] = finish
    body = {"candidates": [candidate], **more}
    return b"data: " + json.dumps(body).encode() + b"\r\n\r\n"


def text(value: str, **more: Any) -> dict[str, Any]:
    return {"text": value, **more}


DONE = chunk(finish="STOP")


class Server:
    """A scripted Gemini API server; it keeps every request it gets."""

    def __init__(self, reply: Callable[[httpx2.Request], httpx2.Response]) -> None:
        self.reply = reply
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.reply(request)

    def http(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle))

    def sent(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


def sse(
    parts: list[bytes], stall: bool = False
) -> Callable[[httpx2.Request], httpx2.Response]:
    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Body(parts, stall),
        )

    return reply


def error(status: int) -> Callable[[httpx2.Request], httpx2.Response]:
    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        body = {"error": {"code": status, "message": "nope", "status": "X"}}
        return httpx2.Response(status, json=body)

    return reply


def scoped(turn: TurnInput) -> str:
    return f"Scope {turn.scope}."


def chat(server: Server, **kwargs: Any) -> GeminiChat:
    return GeminiChat(
        "m",
        api_key="k",
        base_url="http://model.test",
        http_client=server.http(),
        **kwargs,
    )


def test_the_answer_streams_into_one_message_and_history_becomes_contents() -> None:
    server = Server(sse([chunk(text("")), chunk(text("Hel")), chunk(text("lo")), DONE]))
    history = (
        HistoryItem(role="assistant", text="left over", turn_id="t0"),
        HistoryItem(role="user", text="first", turn_id="t1"),
        HistoryItem(role="assistant", text="half", turn_id="t1", interrupted=True),
        HistoryItem(role="assistant", text="", turn_id="t1", interrupted=True),
        HistoryItem(role="user", text="one", turn_id="t2"),
        HistoryItem(role="user", text="again", turn_id="t3"),
    )
    gemini = chat(server, instructions="Be brief.", options={"temperature": 0})
    out = run(gemini, turn("again", history))
    assert out.texts == ["Hello"]
    request = server.requests[-1]
    assert request.url.host == "model.test"
    assert request.url.path.endswith("/models/m:streamGenerateContent")
    sent = server.sent()
    assert sent["contents"] == [
        {"role": "user", "parts": [{"text": "first"}]},
        {"role": "model", "parts": [{"text": "half"}]},
        {"role": "user", "parts": [{"text": "one\n\nagain"}]},
    ]
    assert sent["systemInstruction"]["parts"] == [{"text": "Be brief."}]
    assert sent["generationConfig"]["temperature"] == 0


def test_instructions_from_the_turn_or_none() -> None:
    server = Server(sse([chunk(text("x")), DONE]))
    run(chat(server, instructions=scoped), turn())
    assert server.sent()["systemInstruction"]["parts"] == [{"text": "Scope main."}]

    def nothing(turn: TurnInput) -> str | None:
        del turn

    options: list[str | Callable[[TurnInput], str | None]] = ["", nothing]
    for instructions in options:
        server = Server(sse([chunk(text("x")), DONE]))
        run(chat(server, instructions=instructions), turn())
        assert "systemInstruction" not in server.sent()


def test_thoughts_and_parts_without_text_are_not_part_of_the_answer() -> None:
    parts = [
        chunk(text("plan", thought=True), {"functionCall": {"name": "f", "args": {}}}),
        chunk(text("Hi"), finish="STOP"),
    ]
    assert run(chat(Server(sse(parts))), turn()).texts == ["Hi"]


def test_an_answer_without_text_opens_no_message() -> None:
    assert run(chat(Server(sse([chunk(text("")), DONE]))), turn()).texts == []


def test_an_answer_cut_by_max_tokens_still_counts_as_an_answer() -> None:
    parts = [chunk(text("Hel"), finish="MAX_TOKENS")]
    assert run(chat(Server(sse(parts))), turn()).texts == ["Hel"]


@pytest.mark.parametrize(
    "finish", ["SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"]
)
def test_a_blocked_answer_ends_the_turn_as_refused(finish: str) -> None:
    out = Emitter()
    server = Server(sse([chunk(text("I")), chunk(finish=finish)]))
    with pytest.raises(TurnError) as raised:
        asyncio.run(chat(server)(turn(), out))
    assert (raised.value.code, raised.value.retryable) == ("model_refused", False)
    assert out.texts == ["I"]


def test_a_blocked_prompt_ends_the_turn_as_refused() -> None:
    blocked = b'data: {"promptFeedback": {"blockReason": "SAFETY"}}\r\n\r\n'
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse([blocked]))), turn())
    assert raised.value.code == "model_refused"


@pytest.mark.parametrize(
    "parts",
    [
        [chunk(text("Hel"))],
        [chunk(text("Hel")), chunk(finish="OTHER")],
        [chunk(text("Hel")), chunk(finish="MALFORMED_FUNCTION_CALL")],
    ],
)
def test_an_answer_that_stops_unfinished_fails_the_turn(parts: list[bytes]) -> None:
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse(parts))), turn())
    assert (raised.value.code, raised.value.retryable) == ("model_stream_ended", True)


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (401, "model_auth_failed", False),
        (403, "model_auth_failed", False),
        (404, "model_not_found", False),
        (400, "model_request_refused", False),
        (429, "model_rate_limited", True),
        (408, "model_unavailable", True),
        (500, "model_unavailable", True),
        (503, "model_unavailable", True),
    ],
)
def test_model_errors_end_the_turn_with_a_code(
    status: int, code: str, retryable: bool
) -> None:
    with pytest.raises(TurnError) as raised:
        run(chat(Server(error(status))), turn())
    assert (raised.value.code, raised.value.retryable) == (code, retryable)
    assert "nope" not in raised.value.message


@pytest.mark.parametrize(
    "failure", [httpx2.ConnectError("refused"), httpx2.ReadTimeout("slow")]
)
def test_an_unreachable_model_server_is_retryable(failure: httpx2.HTTPError) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        raise failure

    with pytest.raises(TurnError) as raised:
        run(chat(Server(reply)), turn())
    assert (raised.value.code, raised.value.retryable) == ("model_unavailable", True)


@pytest.mark.parametrize(
    "broken",
    [
        b"data: {not json\r\n\r\n",
        b'data: {"candidates": [{"content": {"parts": [{"text": 5}]}}]}\r\n\r\n',
    ],
)
def test_a_broken_chunk_fails_the_turn(broken: bytes) -> None:
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse([chunk(text("a")), broken, DONE]))), turn())
    assert raised.value.code == "model_stream_ended"


@pytest.mark.parametrize(
    "stray",
    [
        b'data: {"candidates": []}\r\n\r\n',
        b'data: {"candidates": [{"index": 1, "content": {"parts": [{"text": "B"}]}}]}'
        b"\r\n\r\n",
        b'data: {"usageMetadata": {"totalTokenCount": 3}}\r\n\r\n',
        b'data: {"candidates": [{"content": null}]}\r\n\r\n',
    ],
)
def test_chunks_without_answer_text_are_tolerated(stray: bytes) -> None:
    parts = [chunk(text("Hel")), stray, chunk(text("lo")), DONE]
    assert run(chat(Server(sse(parts))), turn()).texts == ["Hello"]


@pytest.mark.parametrize("in_write", [False, True])
def test_a_cancelled_turn_closes_the_model_stream(in_write: bool) -> None:
    body = Body([chunk(text("a"))], stall=True)

    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        )

    async def scenario() -> None:
        out = Emitter(hold=in_write)
        task = asyncio.create_task(chat(Server(reply))(turn(), out))
        for _ in range(50):
            await asyncio.sleep(0)
        assert out.texts == ["a"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert body.closed

    asyncio.run(scenario())


def test_two_turns_at_once_close_only_their_own_stream() -> None:
    bodies: list[Body] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        bodies.append(Body([chunk(text("a"))], stall=True))
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=bodies[-1]
        )

    async def scenario() -> None:
        gemini = chat(Server(reply))
        first = asyncio.create_task(gemini(turn(), Emitter()))
        second = asyncio.create_task(gemini(turn(), Emitter()))
        for _ in range(50):
            await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert [body.closed for body in bodies] == [True, False]
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second

    asyncio.run(scenario())


@pytest.mark.parametrize("finish", ["MODEL_ARMOR", "LANGUAGE", "IMAGE_RECITATION"])
def test_other_policy_finishes_are_refused_too(finish: str) -> None:
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse([chunk(text("a")), chunk(finish=finish)]))), turn())
    assert raised.value.code == "model_refused"


def test_a_block_is_not_undone_by_a_later_stop() -> None:
    parts = [chunk(text("a"), finish="SAFETY"), DONE]
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse(parts))), turn())
    assert raised.value.code == "model_refused"


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (ssl.SSLError("bad record"), "model_unavailable"),
        (ConnectionResetError("reset"), "model_unavailable"),
        (google.auth.exceptions.RefreshError("expired"), "model_auth_failed"),
    ],
)
def test_errors_the_library_does_not_wrap_get_a_code(
    failure: Exception, code: str
) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        raise failure

    with pytest.raises(TurnError) as raised:
        run(chat(Server(reply)), turn())
    assert raised.value.code == code


def test_adapters_that_share_an_http_client_add_one_hook() -> None:
    server = Server(sse([chunk(text("x")), DONE]))
    http = server.http()
    for _ in range(3):
        GeminiChat("m", api_key="k", http_client=http)
    assert len(http.event_hooks["response"]) == 1


def test_the_default_client_serves_one_event_loop_after_another() -> None:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            body = chunk(text("hi"), finish="STOP")
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        gemini = GeminiChat(
            "m", api_key="k", base_url=f"http://127.0.0.1:{http.server_port}"
        )
        assert [run(gemini, turn()).texts for _ in range(2)] == [["hi"], ["hi"]]
    finally:
        http.shutdown()
        http.server_close()


def test_a_cancelled_turn_closes_the_stream_of_the_default_client() -> None:
    closed = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            body = chunk(text("a"))
            self.wfile.write(b"%x\r\n%s\r\n" % (len(body), body))
            self.wfile.flush()
            if self.rfile.read(1) == b"":
                closed.set()

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    async def scenario() -> None:
        url = f"http://127.0.0.1:{http.server_port}"
        out = Emitter(hold=True)
        task = asyncio.create_task(
            GeminiChat("m", api_key="k", base_url=url)(turn(), out)
        )
        while out.texts != ["a"]:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Checked while the loop runs: closing the loop closes every socket.
        assert await asyncio.to_thread(closed.wait, 2)

    try:
        asyncio.run(scenario())
    finally:
        http.shutdown()
        http.server_close()


def test_the_default_client_reads_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GENAI_USE_ENTERPRISE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    server = Server(sse([chunk(text("x")), DONE]))
    run(
        GeminiChat("m", base_url="http://model.test", http_client=server.http()), turn()
    )
    assert "env-key" in " ".join(server.requests[-1].headers.values())
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(ValueError, match="API key"):
        GeminiChat("m")


def test_without_the_extra_gemini_chat_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tack_kit.adapters as adapters

    for name in ("google", "google.genai", "httpx2", "tack_kit.adapters.gemini"):
        with monkeypatch.context() as patch:
            for cached in list(sys.modules):
                if cached.startswith(("google", "tack_kit.adapters.gemini")):
                    patch.delitem(sys.modules, cached)
            patch.setitem(sys.modules, name, None)
            with pytest.raises(ModuleNotFoundError, match=r"tack-kit\[gemini\]"):
                adapters.GeminiChat  # noqa: B018
