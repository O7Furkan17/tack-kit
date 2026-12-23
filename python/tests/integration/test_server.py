"""The server's behaviour that the HTTP fixtures do not script: streams, startup
and shutdown, mounting, body limits, CORS and list cursors."""

import asyncio
import json
import logging
import signal
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from tack_kit.clock import ManualClock
from tack_kit.contract import Capability
from tack_kit.hooks import Caller, Headers, Intent
from tack_kit.server import ChatServer
from tack_kit.settings import Cors, Settings
from tack_kit.turns import RunEmitter, TurnInput

START = 1_764_000_000_000
V = {"tack-kit-contract": "0.1.0"}
AUTH = {"authorization": "Bearer t", **V}
JSON = {**AUTH, "content-type": "application/json"}


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


class Client:
    """Drives an ASGI app one request at a time, or holds a stream open."""

    def __init__(self, app: ChatServer) -> None:
        self.app = app

    def _scope(
        self, method: str, path: str, headers: dict[str, str], root: str = ""
    ) -> dict[str, Any]:
        path, _, query = path.partition("?")
        return {
            "type": "http",
            "method": method,
            "path": path,
            "raw_path": path.encode(),
            "root_path": root,
            "query_string": query.encode(),
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }

    async def call(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes = b"",
        root: str = "",
        chunks: list[bytes] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        parts = list(chunks) if chunks is not None else [body]

        async def receive() -> dict[str, Any]:
            if parts:
                chunk = parts.pop(0)
                return {"type": "http.request", "body": chunk, "more_body": bool(parts)}
            await asyncio.Event().wait()
            raise AssertionError

        sent: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        await asyncio.wait_for(
            self.app(self._scope(method, path, headers, root), receive, send), 5
        )
        heads = {k.decode(): v.decode() for k, v in sent[0]["headers"]}
        return sent[0]["status"], heads, b"".join(m.get("body", b"") for m in sent[1:])

    @asynccontextmanager
    async def stream(
        self, path: str, headers: dict[str, str] = AUTH
    ) -> AsyncGenerator["Stream"]:
        stream = Stream()
        task = asyncio.create_task(
            self.app(self._scope("GET", path, headers), stream.receive, stream.send)
        )
        stream.task = task
        await settle()
        try:
            yield stream
        finally:
            stream.disconnect()
            await asyncio.wait_for(task, 5)


class Stream:
    """One open stream: what it sent, and a way to hang up."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self._gone = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def receive(self) -> dict[str, Any]:
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: dict[str, Any]) -> None:
        self.messages.append(message)

    def disconnect(self) -> None:
        self._gone.set()

    @property
    def status(self) -> int:
        return self.messages[0]["status"]

    @property
    def text(self) -> str:
        return b"".join(m.get("body", b"") for m in self.messages[1:]).decode()

    @property
    def closed(self) -> bool:
        return any(
            m["type"] == "http.response.body" and not m.get("more_body", False)
            for m in self.messages
        )

    def seqs(self) -> list[int]:
        return [int(ln[4:]) for ln in self.text.split("\n") if ln.startswith("id: ")]


async def idle(turn: TurnInput, out: RunEmitter) -> None:
    del turn, out
    await asyncio.Event().wait()


async def reply(turn: TurnInput, out: RunEmitter) -> None:
    async with out.message() as message:
        await message.write(f"echo {turn.text}")


def server(
    handler: Any = reply,
    settings: Settings | None = None,
    expires: int | None = None,
) -> tuple[ChatServer, ManualClock]:
    clock = ManualClock(START)

    async def authenticate(headers: Headers) -> Caller | None:
        if headers.get("authorization") != "Bearer t":
            return None
        return Caller("alice", expires_at_ms=expires)

    app = ChatServer(
        handler,
        authenticate=authenticate,
        settings=settings or Settings(delta_merge_ms=0),
        clock=clock,
        recovery_sweep=False,
    )
    return app, clock


async def conversation(client: Client) -> str:
    status, _, body = await client.call(
        "POST", "/conversations", JSON, b'{"scope":"main"}'
    )
    assert status == 201
    return json.loads(body)["id"]


async def turn(client: Client, conv: str, key: str, text: str = "hi") -> None:
    body = json.dumps({"clientTurnId": key, "text": text}).encode()
    status, _, _ = await client.call("POST", f"/conversations/{conv}/turns", JSON, body)
    assert status == 202


def test_every_route_answers_503_until_the_server_runs() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        status, heads, body = await client.call("GET", "/conversations", AUTH)
        assert (status, heads["retry-after"], json.loads(body)["code"]) == (
            503,
            "1",
            "unavailable",
        )
        async with app.running():
            assert (await client.call("GET", "/conversations", AUTH))[0] == 200
        assert (await client.call("GET", "/conversations", AUTH))[0] == 503

    asyncio.run(scenario())


def test_the_lifespan_protocol_starts_and_stops_the_server() -> None:
    async def scenario() -> None:
        app, _ = server()
        inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        outbox: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            outbox.append(message)

        task = asyncio.create_task(app({"type": "lifespan"}, inbox.get, send))
        await inbox.put({"type": "lifespan.startup"})
        await settle()
        assert outbox == [{"type": "lifespan.startup.complete"}]
        assert (await Client(app).call("GET", "/conversations", AUTH))[0] == 200
        await inbox.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(task, 5)
        assert outbox[-1] == {"type": "lifespan.shutdown.complete"}
        assert (await Client(app).call("GET", "/conversations", AUTH))[0] == 503

    asyncio.run(scenario())


def test_startup_warns_once_about_the_per_caller_limits_that_are_off(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario(settings: Settings) -> list[str]:
        caplog.clear()
        app, _ = server(settings=settings)
        with caplog.at_level(logging.WARNING, logger="tack_kit.server"):
            async with app.running():
                pass
        return [r.getMessage() for r in caplog.records]

    off = asyncio.run(scenario(Settings()))
    assert len(off) == 1
    for name in (
        "activeTurnsMaxPerCaller",
        "conversationsCreatePerMinute",
        "streamsMaxPerCaller",
    ):
        assert name in off[0]
    some = asyncio.run(scenario(Settings(streams_max_per_caller=3)))
    assert len(some) == 1
    assert "streamsMaxPerCaller" not in some[0]
    assert "activeTurnsMaxPerCaller" in some[0]
    on = Settings(
        active_turns_max_per_caller=5,
        conversations_create_per_minute=5,
        streams_max_per_caller=3,
    )
    assert asyncio.run(scenario(on)) == []


def test_a_declared_length_over_the_limit_answers_413_before_the_body_is_read() -> None:
    async def scenario() -> None:
        app, _ = server(settings=Settings(body_max_bytes=100))
        client = Client(app)
        async with app.running():
            headers = {**JSON, "content-length": "101"}
            status, heads, body = await client.call(
                "POST", "/conversations", headers, chunks=[]
            )
            assert (status, json.loads(body)["code"]) == (413, "body_too_large")
            assert heads["connection"] == "close"
            odd = {**JSON, "content-length": "\u00b2"}
            status, _, _ = await client.call(
                "POST", "/conversations", odd, b'{"scope":"main"}'
            )
            assert status == 201

    asyncio.run(scenario())


def test_a_body_sent_in_chunks_is_refused_once_it_passes_the_limit() -> None:
    async def scenario() -> None:
        app, _ = server(settings=Settings(body_max_bytes=20))
        client = Client(app)
        async with app.running():
            status, _, _ = await client.call(
                "POST", "/conversations", JSON, chunks=[b'{"scope":', b'"main"}']
            )
            assert status == 201
            status, _, body = await client.call(
                "POST", "/conversations", JSON, chunks=[b"{" * 15, b" " * 6, b"}"]
            )
            assert (status, json.loads(body)["code"]) == (413, "body_too_large")

    asyncio.run(scenario())


def test_a_depth_past_any_parser_limit_answers_422() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        async with app.running():
            deep = b'{"scope":"main","context":' + b"[" * 5000 + b"]" * 5000 + b"}"
            status, _, body = await client.call("POST", "/conversations", JSON, deep)
            assert (status, json.loads(body)["code"]) == (422, "invalid_request")
            text = b'{"scope":"main","context":{"a":"' + b"[" * 40 + b'"}}'
            assert (await client.call("POST", "/conversations", JSON, text))[0] == 201

    asyncio.run(scenario())


def test_a_mounted_server_does_not_serve_a_longer_prefix() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        async with app.running():
            status, _, _ = await client.call(
                "GET", "/api/conversations", AUTH, root="/api"
            )
            assert status == 200
            status, _, _ = await client.call(
                "GET", "/apix/conversations", AUTH, root="/api"
            )
            assert status == 404

    asyncio.run(scenario())


def test_a_stream_sends_live_records_and_keepalives_until_its_lifetime_ends() -> None:
    async def scenario() -> None:
        app, clock = server(settings=Settings(delta_merge_ms=0, stream_max_seconds=40))
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            async with client.stream(f"/conversations/{conv}/stream?after=0") as s:
                assert s.status == 200
                assert s.seqs() == []
                await turn(client, conv, "k1")
                await settle()
                assert s.seqs() == list(range(1, 9))
                assert '"delta":"echo hi"' in s.text
                clock.advance(15_000)
                await settle()
                assert s.text.endswith(": keepalive\n\n")
                assert not s.closed
                clock.advance(24_999)
                await settle()
                assert not s.closed
                clock.advance(1)
                await settle()
                assert s.closed

    asyncio.run(scenario())


def test_a_stream_writes_a_first_block_at_once_so_proxies_pass_the_head_on() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            async with client.stream(f"/conversations/{conv}/stream?after=0") as s:
                assert s.messages[1]["body"] == b"retry: 3000\n\n"
                assert s.seqs() == []

    asyncio.run(scenario())


def test_a_stream_closes_when_the_credential_expires() -> None:
    async def scenario() -> None:
        app, clock = server(expires=START + 5_000)
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            async with client.stream(f"/conversations/{conv}/stream") as s:
                clock.advance(4_999)
                await settle()
                assert not s.closed
                clock.advance(1)
                await settle()
                assert s.closed

    asyncio.run(scenario())


def test_a_stream_closes_after_the_archive_run_ends() -> None:
    async def scenario() -> None:
        app, _ = server(handler=idle)
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            await turn(client, conv, "k1")
            async with client.stream(f"/conversations/{conv}/stream") as s:
                assert not s.closed
                status, _, _ = await client.call(
                    "POST", f"/conversations/{conv}/archive", JSON, b"{}"
                )
                assert status == 200
                await settle()
                assert s.closed
                assert '"tack-kit.conversation_archived"' in s.text
                assert s.text.rstrip().endswith('"outcome":{"type":"cancelled"}}')

    asyncio.run(scenario())


def test_a_hang_up_ends_the_stream_and_frees_its_slot() -> None:
    async def scenario() -> None:
        settings = Settings(delta_merge_ms=0, streams_max_per_caller=1)
        app, _ = server(settings=settings)
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            path = f"/conversations/{conv}/stream"
            async with client.stream(path) as first:
                assert first.status == 200
                status, _, body = await client.call("GET", path, AUTH)
                assert (status, json.loads(body)["code"]) == (429, "rate_limited")
            assert first.task is not None
            assert first.task.done()
            async with client.stream(path) as second:
                assert second.status == 200

    asyncio.run(scenario())


def test_leaving_running_closes_open_streams() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        stream = Stream()
        async with app.running():
            conv = await conversation(client)
            scope = client._scope("GET", f"/conversations/{conv}/stream", AUTH)  # pyright: ignore[reportPrivateUsage]
            task = asyncio.create_task(app(scope, stream.receive, stream.send))
            await settle()
            assert stream.status == 200
        await asyncio.wait_for(task, 5)
        assert stream.closed

    asyncio.run(scenario())


class Host:
    """A server that installs its exit handler on SIGTERM, as uvicorn does."""

    def __init__(self) -> None:
        self.should_exit = False

    def handle_exit(self, sig: int, frame: object) -> None:
        del sig, frame
        self.should_exit = True


def test_streams_close_when_the_host_server_starts_to_exit() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        stream = Stream()
        host = Host()
        previous = signal.signal(signal.SIGTERM, host.handle_exit)
        try:
            async with app.running():
                conv = await conversation(client)
                scope = client._scope("GET", f"/conversations/{conv}/stream", AUTH)  # pyright: ignore[reportPrivateUsage]
                task = asyncio.create_task(app(scope, stream.receive, stream.send))
                await settle()
                assert stream.status == 200
                host.should_exit = True
                await asyncio.wait_for(task, 2)
                assert stream.closed
                status, _, _ = await client.call("GET", "/health", V)
                assert status == 503
        finally:
            signal.signal(signal.SIGTERM, previous)

    asyncio.run(scenario())


def test_drain_closes_open_streams_and_refuses_new_requests() -> None:
    async def scenario() -> None:
        app, _ = server()
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            async with client.stream(f"/conversations/{conv}/stream") as stream:
                app.drain()
                assert stream.task is not None
                await asyncio.wait_for(stream.task, 1)
                assert stream.closed
            status, _, _ = await client.call("GET", "/health", V)
            assert status == 503

    asyncio.run(scenario())


class StalledStream(Stream):
    """A reader that takes the head and then never reads again."""

    async def send(self, message: dict[str, Any]) -> None:
        self.messages.append(message)
        if message["type"] == "http.response.body":
            await asyncio.Event().wait()


def test_a_reader_that_stops_reading_loses_its_stream_at_the_lifetime() -> None:
    async def scenario() -> None:
        app, _ = server(
            settings=Settings(
                delta_merge_ms=0, stream_max_seconds=1, streams_max_per_caller=1
            )
        )
        client = Client(app)
        stalled = StalledStream()
        async with app.running():
            conv = await conversation(client)
            await turn(client, conv, "k1")
            scope = client._scope("GET", f"/conversations/{conv}/stream", AUTH)  # pyright: ignore[reportPrivateUsage]
            task = asyncio.create_task(app(scope, stalled.receive, stalled.send))
            await settle()
            assert stalled.status == 200
            await asyncio.wait_for(task, 3)
            async with client.stream(f"/conversations/{conv}/stream") as fresh:
                assert fresh.status == 200

    asyncio.run(scenario())


def test_a_cursor_ahead_of_the_log_waits_for_it() -> None:
    async def scenario() -> None:
        clock = ManualClock(START)

        async def authenticate(headers: Headers) -> Caller | None:
            del headers
            return Caller("alice")

        app = ChatServer(
            reply,
            authenticate=authenticate,
            settings=Settings(delta_merge_ms=0),
            clock=clock,
            recovery_sweep=False,
        )
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            path = f"/conversations/{conv}/events?after=2"
            pending = asyncio.create_task(client.call("GET", path, AUTH))
            await settle()
            assert not pending.done()
            await turn(client, conv, "k1")
            status, _, body = await asyncio.wait_for(pending, 5)
            assert status == 200
            assert json.loads(body)["events"][0]["seq"] == 3
            late = asyncio.create_task(client.call("GET", f"{path[:-1]}99", AUTH))
            await settle()
            clock.advance(2_000)
            status, _, body = await asyncio.wait_for(late, 5)
            assert (status, json.loads(body)["code"]) == (409, "cursor_ahead")

    asyncio.run(scenario())


def test_an_allowed_origin_sees_the_response_headers() -> None:
    async def scenario() -> None:
        clock = ManualClock(START)

        async def authenticate(headers: Headers) -> Caller | None:
            del headers
            return Caller("alice")

        cors = Cors(origins=frozenset({"https://app.example"}), credentials=False)
        app = ChatServer(
            reply,
            authenticate=authenticate,
            settings=Settings(cors=cors),
            clock=clock,
        )
        client = Client(app)
        async with app.running():
            ok = {**AUTH, "origin": "https://app.example"}
            _, heads, _ = await client.call("GET", "/conversations", ok)
            assert heads["access-control-allow-origin"] == "https://app.example"
            assert heads["access-control-expose-headers"] == (
                "Tack-Kit-Contract, Retry-After"
            )
            assert heads["vary"] == "Origin"
            assert "access-control-allow-credentials" not in heads
            other = {**AUTH, "origin": "https://evil.example"}
            _, heads, _ = await client.call("GET", "/conversations", other)
            assert "access-control-allow-origin" not in heads
            assert heads["vary"] == "Origin"

    asyncio.run(scenario())


def test_head_answers_405_without_a_body() -> None:
    async def scenario() -> None:
        app, _ = server()
        async with app.running():
            status, heads, body = await Client(app).call("HEAD", "/conversations", AUTH)
            assert (status, heads["allow"], body) == (405, "GET, POST", b"")

    asyncio.run(scenario())


def test_a_list_cursor_works_only_with_the_query_that_made_it() -> None:
    async def scenario() -> None:
        app, clock = server()
        client = Client(app)
        async with app.running():
            for _ in range(3):
                clock.advance(1)
                await conversation(client)
            _, _, body = await client.call("GET", "/conversations?limit=2", AUTH)
            page = json.loads(body)
            cursor = page["nextCursor"]
            _, _, body = await client.call(
                "GET", f"/conversations?limit=2&cursor={cursor}", AUTH
            )
            rest = json.loads(body)
            assert len(rest["conversations"]) == 1
            assert "nextCursor" not in rest
            status, _, _ = await client.call(
                "GET", f"/conversations?limit=2&cursor={cursor}%00", AUTH
            )
            assert status == 422
            for other in ("scope=main", "archived=true"):
                status, _, _ = await client.call(
                    "GET", f"/conversations?{other}&cursor={cursor}", AUTH
                )
                assert status == 422

    asyncio.run(scenario())


def test_a_body_of_exactly_the_limit_is_read() -> None:
    async def scenario() -> None:
        app, _ = server(settings=Settings(body_max_bytes=16))
        async with app.running():
            status, _, _ = await Client(app).call(
                "POST", "/conversations", JSON, chunks=[b'{"scope":', b'"main"}']
            )
            assert status == 201
            declared = {**JSON, "content-length": "16"}
            status, _, _ = await Client(app).call(
                "POST", "/conversations", declared, b'{"scope":"main"}'
            )
            assert status == 201

    asyncio.run(scenario())


def test_a_bad_after_answers_422_before_the_conversation_is_looked_up() -> None:
    async def scenario() -> None:
        app, _ = server()
        async with app.running():
            path = "/conversations/nope/events?after=9007199254740992"
            status, _, body = await Client(app).call("GET", path, AUTH)
            assert (status, json.loads(body)["code"]) == (422, "invalid_request")

    asyncio.run(scenario())


def test_an_intent_the_listing_offers_is_accepted_without_registering_it() -> None:
    async def scenario() -> None:
        clock = ManualClock(START)

        async def authenticate(headers: Headers) -> Caller | None:
            del headers
            return Caller("alice")

        async def listing(caller: str, scope: str) -> list[Capability]:
            del caller, scope
            return [Capability(id="x", label="Do X", intent="do_x")]

        app = ChatServer(
            reply,
            authenticate=authenticate,
            capabilities=listing,
            settings=Settings(delta_merge_ms=0),
            clock=clock,
        )
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            body = b'{"clientTurnId":"k1","intent":"do_x"}'
            status, _, _ = await client.call(
                "POST", f"/conversations/{conv}/intents", JSON, body
            )
            assert status == 202
            other = b'{"clientTurnId":"k2","intent":"do_y"}'
            status, _, raw = await client.call(
                "POST", f"/conversations/{conv}/intents", JSON, other
            )
            assert (status, json.loads(raw)["code"]) == (422, "intent_unknown")

    asyncio.run(scenario())


def test_one_scope_written_as_a_string_is_refused() -> None:
    with pytest.raises(TypeError):
        Intent("x", scopes="help-panel")
    assert Intent("x", scopes="*").scopes == "*"


def test_send_now_before_the_handler_steers_stops_its_run() -> None:
    async def late(turn: TurnInput, out: RunEmitter) -> None:
        if turn.text == "first":
            await asyncio.Event().wait()
        while True:
            await out.wait_send_now()
            await out.steer()

    async def scenario() -> None:
        app, _ = server(handler=late)
        client = Client(app)
        async with app.running():
            conv = await conversation(client)
            await turn(client, conv, "k1", "first")
            await turn(client, conv, "k2", "second")
            _, _, body = await client.call(
                "POST",
                f"/conversations/{conv}/turns/{await last_turn(client, conv)}/send-now",
                JSON,
                b"{}",
            )
            assert json.loads(body)["status"] == "running"
            _, _, raw = await client.call(
                "GET", f"/conversations/{conv}/events?after=0", AUTH
            )
            outcomes = [
                e["event"]["outcome"]["type"]
                for e in json.loads(raw)["events"]
                if e["event"]["type"] == "RUN_FINISHED"
            ]
            assert outcomes == ["cancelled"]

    asyncio.run(scenario())


async def last_turn(client: Client, conv: str) -> str:
    _, _, raw = await client.call("GET", f"/conversations/{conv}/events?after=0", AUTH)
    queued = [
        e["event"]["value"]["turnId"]
        for e in json.loads(raw)["events"]
        if e["event"].get("name") == "tack-kit.turn_queued"
    ]
    return queued[-1]
