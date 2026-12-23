"""The model adapters, against a scripted model server."""

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI

from tack_kit.adapters import FakeModel, OpenAIChat
from tack_kit.turns import HistoryItem, JoinedTurn, TurnError, TurnInput


class Writer:
    def __init__(self, out: "Emitter") -> None:
        self.out = out

    @property
    def message_id(self) -> str:
        return "m"

    async def write(self, text: str) -> None:
        self.out.texts[-1] += text
        await asyncio.sleep(0)
        if self.out.hold:
            await asyncio.Event().wait()


class Emitter:
    """Collects what a handler writes."""

    def __init__(self, hold: bool = False) -> None:
        self.texts: list[str] = []
        self.hold = hold

    @asynccontextmanager
    async def message(self) -> AsyncGenerator[Writer]:
        self.texts.append("")
        yield Writer(self)

    @asynccontextmanager
    async def tool(self, label: str | None) -> AsyncGenerator[None]:
        del label
        yield

    async def wait_send_now(self) -> None:
        await asyncio.Event().wait()

    async def steer(self) -> tuple[JoinedTurn, ...]:
        return ()


def turn(text: str = "hi", history: tuple[HistoryItem, ...] | None = None) -> TurnInput:
    return TurnInput(
        conversation_id="c1",
        turn_id="t2",
        caller_id="alice",
        scope="main",
        context=None,
        text=text,
        page_context=None,
        joined=(),
        history=history
        if history is not None
        else (HistoryItem(role="user", text=text, turn_id="t2"),),
    )


def chunk(content: str | None = None, finish: str | None = None) -> bytes:
    delta: dict[str, Any] = {} if content is None else {"content": content}
    body = {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return b"data: " + json.dumps(body).encode() + b"\n\n"


USAGE = (
    b'data: {"id":"x","object":"chat.completion.chunk","created":0,"model":"m",'
    b'"choices":[],"usage":{"prompt_tokens":1,"completion_tokens":1,'
    b'"total_tokens":2}}\n\n'
)


class Body(httpx2.AsyncByteStream):
    """An SSE body that can stall and that records being closed."""

    def __init__(self, parts: list[bytes], stall: bool = False) -> None:
        self.parts = parts
        self.stall = stall
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            yield part
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


class Server:
    """A scripted model server; it keeps every request it gets."""

    def __init__(self, answer: Callable[[httpx2.Request], httpx2.Response]) -> None:
        self.answer = answer
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.answer(request)

    def client(self) -> AsyncOpenAI:
        return AsyncOpenAI(
            api_key="k",
            base_url="http://model.test/v1",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle)),
        )

    def sent(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


def sse(
    parts: list[bytes], stall: bool = False
) -> Callable[[httpx2.Request], httpx2.Response]:
    def answer(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Body(parts, stall),
        )

    return answer


def error(status: int) -> Callable[[httpx2.Request], httpx2.Response]:
    def answer(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(status, json={"error": {"message": "nope"}})

    return answer


def run(handler: Any, input: TurnInput) -> Emitter:
    out = Emitter()
    asyncio.run(handler(input, out))
    return out


def test_the_answer_streams_into_one_message_and_history_becomes_messages() -> None:
    server = Server(
        sse(
            [
                chunk(""),
                chunk("Hel"),
                chunk(None),
                chunk("lo"),
                chunk(finish="stop"),
                USAGE,
            ]
        )
    )
    history = (
        HistoryItem(role="user", text="first", turn_id="t1"),
        HistoryItem(role="assistant", text="half", turn_id="t1", interrupted=True),
        HistoryItem(role="assistant", text="", turn_id="t1", interrupted=True),
        HistoryItem(role="user", text="again", turn_id="t2"),
    )
    chat = OpenAIChat(
        "m",
        client=server.client(),
        instructions="Be brief.",
        options={"temperature": 0},
    )
    out = run(chat, turn("again", history))
    assert out.texts == ["Hello"]
    sent = server.sent()
    assert sent["model"] == "m"
    assert sent["stream"] is True
    assert sent["temperature"] == 0
    assert sent["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "half"},
        {"role": "user", "content": "again"},
    ]


def test_instructions_can_depend_on_the_turn() -> None:
    server = Server(sse([chunk("x"), chunk(finish="stop")]))
    chat = OpenAIChat(
        "m", client=server.client(), instructions=lambda t: f"Scope {t.scope}."
    )
    run(chat, turn())
    assert server.sent()["messages"][0] == {"role": "system", "content": "Scope main."}


def test_an_answer_without_text_opens_no_message() -> None:
    server = Server(sse([chunk(""), chunk(finish="stop")]))
    out = run(OpenAIChat("m", client=server.client()), turn())
    assert out.texts == []


def test_a_stream_that_ends_without_a_finish_reason_fails_the_turn() -> None:
    server = Server(sse([chunk("Hel")]))
    with pytest.raises(TurnError) as raised:
        run(OpenAIChat("m", client=server.client()), turn())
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
        (409, "model_unavailable", True),
        (500, "model_unavailable", True),
        (503, "model_unavailable", True),
    ],
)
def test_model_errors_end_the_turn_with_a_code(
    status: int, code: str, retryable: bool
) -> None:
    server = Server(error(status))
    with pytest.raises(TurnError) as raised:
        run(OpenAIChat("m", client=server.client()), turn())
    assert (raised.value.code, raised.value.retryable) == (code, retryable)
    assert "nope" not in raised.value.message


def test_an_unreachable_model_server_is_retryable() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(TurnError) as raised:
        run(OpenAIChat("m", client=Server(answer).client()), turn())
    assert (raised.value.code, raised.value.retryable) == ("model_unavailable", True)


def test_a_broken_chunk_fails_the_turn() -> None:
    server = Server(sse([chunk("a"), b"data: {not json\n\n"]))
    with pytest.raises(TurnError) as raised:
        run(OpenAIChat("m", client=server.client()), turn())
    assert raised.value.code == "model_stream_ended"


@pytest.mark.parametrize("in_write", [False, True])
def test_a_cancelled_turn_closes_the_model_stream(in_write: bool) -> None:
    body = Body([chunk("a")], stall=True)

    def answer(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=body
        )

    async def scenario() -> None:
        out = Emitter(hold=in_write)
        task = asyncio.create_task(
            OpenAIChat("m", client=Server(answer).client())(turn(), out)
        )
        for _ in range(50):
            await asyncio.sleep(0)
        assert out.texts == ["a"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert body.closed

    asyncio.run(scenario())


def test_a_local_server_gets_no_openai_key_organization_or_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("OPENAI_ORG_ID", "org-secret")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-secret")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    server = Server(sse([chunk("x"), chunk(finish="stop")]))

    def chat(**kwargs: Any) -> OpenAIChat:
        return OpenAIChat(
            "m",
            http_client=httpx2.AsyncClient(
                transport=httpx2.MockTransport(server.handle)
            ),
            **kwargs,
        )

    run(chat(base_url="http://localhost:11434/v1"), turn())
    headers = server.requests[-1].headers
    assert "secret" not in " ".join(headers.values())
    run(chat(base_url="http://localhost:11434/v1", api_key="local-key"), turn())
    assert server.requests[-1].headers["authorization"] == "Bearer local-key"
    run(chat(), turn())
    headers = server.requests[-1].headers
    assert headers["authorization"] == "Bearer sk-secret"
    assert headers["openai-organization"] == "org-secret"


def test_only_the_first_choice_is_the_answer() -> None:
    def two(index: int, content: str | None, finish: str | None = None) -> bytes:
        delta = {} if content is None else {"content": content}
        body = {
            "id": "x",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "m",
            "choices": [{"index": index, "delta": delta, "finish_reason": finish}],
        }
        return b"data: " + json.dumps(body).encode() + b"\n\n"

    server = Server(sse([two(0, "A"), two(1, "B"), two(1, None, "stop"), two(0, "a")]))
    with pytest.raises(TurnError):
        run(OpenAIChat("m", client=server.client()), turn())
    server = Server(sse([two(1, "B"), two(0, "A"), two(0, None, "stop")]))
    assert run(OpenAIChat("m", client=server.client()), turn()).texts == ["A"]


@pytest.mark.parametrize(
    "event",
    [
        b'{"id":"x","object":"chat.completion.chunk","created":0,"model":"m",'
        b'"choices":[{"index":0,"finish_reason":"stop"}]}',
        b'{"id":"x","object":"chat.completion.chunk","created":0,"model":"m",'
        b'"choices":[{"index":0,"delta":null,"finish_reason":"stop"}]}',
        b'{"id":"x","object":"chat.completion.chunk","created":0,"model":"m",'
        b'"choices":[null]}',
        b"42",
        b"null",
    ],
)
def test_a_finish_chunk_or_stray_chunk_without_a_delta_is_tolerated(
    event: bytes,
) -> None:
    parts = [chunk("Hello"), b"data: " + event + b"\n\n"]
    if b"stop" not in event:
        parts.append(chunk(finish="stop"))
    out = run(OpenAIChat("m", client=Server(sse(parts)).client()), turn())
    assert out.texts == ["Hello"]


@pytest.mark.parametrize(
    "event",
    [
        b'{"id":"x","object":"chat.completion.chunk","created":0,"model":"m",'
        b'"choices":[{"index":0,"delta":{"content":5}}]}',
        b"\xff\xfe",
    ],
)
def test_content_that_is_not_text_ends_the_turn_as_cut_off(event: bytes) -> None:
    parts = [chunk("a"), b"data: " + event + b"\n\n", chunk(finish="stop")]
    with pytest.raises(TurnError) as raised:
        run(OpenAIChat("m", client=Server(sse(parts)).client()), turn())
    assert raised.value.code == "model_stream_ended"


def test_an_error_sent_inside_the_stream_is_retryable() -> None:
    parts = [chunk("a"), b'data: {"error":{"message":"overloaded"}}\n\n']
    with pytest.raises(TurnError) as raised:
        run(OpenAIChat("m", client=Server(sse(parts)).client()), turn())
    assert (raised.value.code, raised.value.retryable) == ("model_unavailable", True)


def test_messages_alternate_and_start_with_the_user() -> None:
    server = Server(sse([chunk("x"), chunk(finish="stop")]))
    history = (
        HistoryItem(role="assistant", text="left over", turn_id="t0"),
        HistoryItem(role="user", text="one", turn_id="t1"),
        HistoryItem(role="user", text="two", turn_id="t2"),
        HistoryItem(role="assistant", text="a", turn_id="t2"),
        HistoryItem(role="assistant", text="b", turn_id="t2"),
        HistoryItem(role="user", text="three", turn_id="t3"),
    )
    run(OpenAIChat("m", client=server.client()), turn("three", history))
    assert server.sent()["messages"] == [
        {"role": "user", "content": "one\n\ntwo"},
        {"role": "assistant", "content": "a\n\nb"},
        {"role": "user", "content": "three"},
    ]


def test_instructions_that_return_nothing_send_no_system_message() -> None:
    def nothing(turn: TurnInput) -> str | None:
        del turn

    options: list[str | Callable[[TurnInput], str | None]] = ["", nothing]
    for instructions in options:
        server = Server(sse([chunk("x"), chunk(finish="stop")]))
        run(OpenAIChat("m", client=server.client(), instructions=instructions), turn())
        assert server.sent()["messages"][0]["role"] == "user"


def test_without_the_extra_openai_chat_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    import tack_kit.adapters as adapters

    for name in ("openai", "httpx2", "tack_kit.adapters.openai"):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(ModuleNotFoundError, match=r"tack-kit\[openai\]"):
        adapters.OpenAIChat  # noqa: B018
    namespace: dict[str, Any] = {}
    exec("from tack_kit.adapters import *", namespace)
    assert "FakeModel" in namespace


def test_the_fake_model_streams_its_reply_word_by_word() -> None:
    out = run(FakeModel(delay_ms=0), turn("hello there"))
    assert out.texts == ["You said: hello there"]
    out = run(FakeModel(reply=lambda t: f"{t.scope}!", delay_ms=0), turn())
    assert out.texts == ["main!"]


def test_the_fake_model_echoes_every_turn_sent_together() -> None:
    together = replace(
        turn("first"),
        joined=(
            JoinedTurn(turn_id="t3", text="second", page_context=None),
            JoinedTurn(turn_id="t4", text="third", page_context=None),
        ),
    )
    out = run(FakeModel(delay_ms=0), together)
    assert out.texts == ["You said: first / second / third"]
