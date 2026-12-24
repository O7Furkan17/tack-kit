"""ClaudeChat against a scripted Messages API server."""

import asyncio
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic import AsyncAnthropic

from adapter_harness import Body, Emitter, run, turn
from tack_kit.adapters import ClaudeChat
from tack_kit.turns import HistoryItem, TurnError, TurnInput


def event(kind: str, **fields: Any) -> bytes:
    data = json.dumps({"type": kind, **fields})
    return f"event: {kind}\ndata: {data}\n\n".encode()


START = event(
    "message_start",
    message={
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "m",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    },
)


def block(index: int, kind: str = "text") -> bytes:
    content: dict[str, Any] = {"type": kind}
    if kind == "text":
        content["text"] = ""
    elif kind == "thinking":
        content |= {"thinking": "", "signature": ""}
    return event("content_block_start", index=index, content_block=content)


def text(value: str, index: int = 0) -> bytes:
    return event(
        "content_block_delta", index=index, delta={"type": "text_delta", "text": value}
    )


def stop(reason: str | None = "end_turn") -> bytes:
    return event(
        "message_delta",
        delta={"stop_reason": reason, "stop_sequence": None},
        usage={"output_tokens": 2},
    ) + event("message_stop")


def answer(*parts: bytes) -> list[bytes]:
    return [START, block(0), *parts]


class Server:
    """A scripted Messages API server; it keeps every request it gets."""

    def __init__(self, reply: Callable[[httpx2.Request], httpx2.Response]) -> None:
        self.reply = reply
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.reply(request)

    def client(self) -> AsyncAnthropic:
        return AsyncAnthropic(
            api_key="k",
            base_url="http://model.test",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle)),
        )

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


def error(
    status: int, kind: str = "api_error"
) -> Callable[[httpx2.Request], httpx2.Response]:
    def reply(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": kind, "message": "nope"}}
        )

    return reply


def scoped(turn: TurnInput) -> str:
    return f"Scope {turn.scope}."


def chat(server: Server, **kwargs: Any) -> ClaudeChat:
    return ClaudeChat("m", client=server.client(), **kwargs)


def test_the_answer_streams_into_one_message_and_history_becomes_messages() -> None:
    server = Server(sse(answer(text(""), text("Hel"), text("lo"), stop())))
    history = (
        HistoryItem(role="assistant", text="left over", turn_id="t0"),
        HistoryItem(role="user", text="first", turn_id="t1"),
        HistoryItem(role="assistant", text="half", turn_id="t1", interrupted=True),
        HistoryItem(role="assistant", text="", turn_id="t1", interrupted=True),
        HistoryItem(role="user", text="one", turn_id="t2"),
        HistoryItem(role="user", text="again", turn_id="t3"),
    )
    claude = chat(server, instructions="Be brief.", options={"temperature": 0})
    out = run(claude, turn("again", history))
    assert out.texts == ["Hello"]
    sent = server.sent()
    assert sent["model"] == "m"
    assert sent["stream"] is True
    assert sent["max_tokens"] == 64000
    assert sent["temperature"] == 0
    assert sent["system"] == "Be brief."
    assert sent["messages"] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "half"},
        {"role": "user", "content": "one\n\nagain"},
    ]


def test_max_tokens_and_instructions_from_the_turn_reach_the_request() -> None:
    server = Server(sse(answer(text("x"), stop())))
    run(chat(server, max_tokens=500, instructions=scoped), turn())
    assert (server.sent()["max_tokens"], server.sent()["system"]) == (
        500,
        "Scope main.",
    )


def test_instructions_that_return_nothing_send_no_system_prompt() -> None:
    def nothing(turn: TurnInput) -> str | None:
        del turn

    options: list[str | Callable[[TurnInput], str | None]] = ["", nothing]
    for instructions in options:
        server = Server(sse(answer(text("x"), stop())))
        run(chat(server, instructions=instructions), turn())
        assert "system" not in server.sent()


def test_thinking_is_not_part_of_the_answer() -> None:
    thinking = event(
        "content_block_delta",
        index=0,
        delta={"type": "thinking_delta", "thinking": "hmm"},
    )
    parts = [START, block(0, "thinking"), thinking, block(1), text("Hi", 1), stop()]
    assert run(chat(Server(sse(parts))), turn()).texts == ["Hi"]


def test_an_answer_without_text_opens_no_message() -> None:
    assert run(chat(Server(sse(answer(text(""), stop())))), turn()).texts == []


def test_an_answer_cut_by_max_tokens_still_counts_as_an_answer() -> None:
    out = run(chat(Server(sse(answer(text("Hel"), stop("max_tokens"))))), turn())
    assert out.texts == ["Hel"]


def test_a_refusal_ends_the_turn_with_its_own_code() -> None:
    server = Server(sse(answer(text("I"), stop("refusal"))))
    out = Emitter()
    with pytest.raises(TurnError) as raised:
        asyncio.run(chat(server)(turn(), out))
    assert (raised.value.code, raised.value.retryable) == ("model_refused", False)
    assert out.texts == ["I"]


@pytest.mark.parametrize(
    "parts",
    [
        answer(text("Hel")),
        answer(text("Hel"), event("message_delta", delta={}, usage={})),
        answer(text("Hel"), stop(None)),
    ],
)
def test_a_stream_that_ends_without_a_stop_reason_fails_the_turn(
    parts: list[bytes],
) -> None:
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
        (413, "model_request_refused", False),
        (429, "model_rate_limited", True),
        (408, "model_unavailable", True),
        (409, "model_unavailable", True),
        (500, "model_unavailable", True),
        (529, "model_unavailable", True),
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
    ("kind", "code"),
    [
        ("overloaded_error", "model_unavailable"),
        ("rate_limit_error", "model_rate_limited"),
    ],
)
def test_an_error_sent_inside_the_stream_is_retryable(kind: str, code: str) -> None:
    failure = event("error", error={"type": kind, "message": "nope"})
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse(answer(text("a"), failure)))), turn())
    assert (raised.value.code, raised.value.retryable) == (code, True)


def test_an_unreachable_model_server_is_retryable() -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(TurnError) as raised:
        run(chat(Server(reply)), turn())
    assert (raised.value.code, raised.value.retryable) == ("model_unavailable", True)


@pytest.mark.parametrize(
    "broken",
    [
        b"event: content_block_delta\ndata: {not json\n\n",
        b"event: content_block_delta\ndata: \xff\xfe\n\n",
        event("content_block_delta", index=0, delta={"type": "text_delta", "text": 5}),
    ],
)
def test_a_broken_event_fails_the_turn(broken: bytes) -> None:
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse(answer(text("a"), broken, stop())))), turn())
    assert raised.value.code == "model_stream_ended"


@pytest.mark.parametrize(
    "stray",
    [
        b"event: ping\ndata: {}\n\n",
        event("content_block_delta", index=0),
        event("content_block_delta", index=0, delta=None),
        event("content_block_stop", index=0),
        event("some_new_event", index=0),
    ],
)
def test_events_without_text_are_tolerated(stray: bytes) -> None:
    out = run(chat(Server(sse(answer(text("Hel"), stray, text("lo"), stop())))), turn())
    assert out.texts == ["Hello"]


@pytest.mark.parametrize("in_write", [False, True])
def test_a_cancelled_turn_closes_the_model_stream(in_write: bool) -> None:
    body = Body(answer(text("a")), stall=True)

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


def test_the_default_client_reads_the_key_and_takes_a_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")
    server = Server(sse(answer(text("x"), stop())))

    def claude(**kwargs: Any) -> ClaudeChat:
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(server.handle))
        return ClaudeChat("m", http_client=http, **kwargs)

    run(claude(), turn())
    assert "sk-ant-env" in " ".join(server.requests[-1].headers.values())
    assert server.requests[-1].url.host == "api.anthropic.com"
    run(claude(api_key="k2", base_url="http://gateway.test"), turn())
    assert "k2" in " ".join(server.requests[-1].headers.values())
    assert server.requests[-1].url.host == "gateway.test"


@pytest.mark.parametrize(
    ("kind", "code", "retryable"),
    [
        ("invalid_request_error", "model_request_refused", False),
        ("authentication_error", "model_auth_failed", False),
        ("not_found_error", "model_not_found", False),
        ("api_error", "model_unavailable", True),
    ],
)
def test_an_error_inside_the_stream_takes_the_code_of_its_type(
    kind: str, code: str, retryable: bool
) -> None:
    failure = event("error", error={"type": kind, "message": "nope"})
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse(answer(text("a"), failure)))), turn())
    assert (raised.value.code, raised.value.retryable) == (code, retryable)


@pytest.mark.parametrize(
    "reason", ["pause_turn", "tool_use", "schema_enforcement_failed"]
)
def test_a_stop_that_leaves_no_answer_to_show_fails_the_turn(reason: str) -> None:
    with pytest.raises(TurnError) as raised:
        run(chat(Server(sse(answer(text("a"), stop(reason))))), turn())
    assert raised.value.code == "model_stream_ended"


def test_a_refusal_is_not_undone_by_a_later_stop_reason() -> None:
    server = Server(sse(answer(text("a"), stop("refusal"), stop("end_turn"))))
    with pytest.raises(TurnError) as raised:
        run(chat(server), turn())
    assert raised.value.code == "model_refused"


def _no_credentials(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    for name in list(os.environ):
        if name.startswith("ANTHROPIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))


def test_without_credentials_the_adapter_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_credentials(monkeypatch, tmp_path)
    with pytest.raises(anthropic.AnthropicError, match="ant auth login"):
        ClaudeChat("m")


def test_a_sign_in_whose_credentials_cannot_be_read_fails_as_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_credentials(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
    (tmp_path / "configs").mkdir()
    profile = {"authentication": {"type": "user_oauth", "client_id": "x"}}
    (tmp_path / "configs" / "default.json").write_text(json.dumps(profile))
    server = Server(sse(answer(text("x"), stop())))
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(server.handle))
    with pytest.raises(TurnError) as raised:
        run(ClaudeChat("m", http_client=http), turn())
    assert (raised.value.code, raised.value.retryable) == ("model_auth_failed", False)
    assert server.requests == []


def test_without_the_extra_claude_chat_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tack_kit.adapters as adapters

    for name in ("anthropic", "httpx2", "tack_kit.adapters.claude"):
        with monkeypatch.context() as patch:
            for cached in list(sys.modules):
                if cached.startswith(("anthropic", "tack_kit.adapters.claude")):
                    patch.delitem(sys.modules, cached)
            patch.setitem(sys.modules, name, None)
            with pytest.raises(ModuleNotFoundError, match=r"tack-kit\[anthropic\]"):
                adapters.ClaudeChat  # noqa: B018
