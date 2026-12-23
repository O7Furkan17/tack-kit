"""Replays every HTTP fixture against the server, as an ASGI client."""

import asyncio
import base64
import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from contract_schema import CONTRACT_DIR

from tack_kit.clock import ManualClock
from tack_kit.contract import Capability, CardAction, EventRecord
from tack_kit.contract.http_fixtures import (
    ClockStep,
    Exchange,
    HandlerStep,
    HttpFixture,
)
from tack_kit.contract.wire import JsonObject
from tack_kit.hooks import Caller, CardKind, Headers, Intent
from tack_kit.log.kernel import Plan
from tack_kit.log.serialize import record_json
from tack_kit.server import ChatServer
from tack_kit.settings import Cors, Settings
from tack_kit.store import LocalNotifier, MemoryStore, Need, Step
from tack_kit.turns import RunEmitter, TurnInput

FIXTURES = CONTRACT_DIR / "fixtures"
FILES = sorted((FIXTURES / "http").glob("*.json"))
CALLERS = {"tok-alice": "alice", "tok-bob": "bob"}
_LIMIT_NAMES = {
    "bodyMaxBytes": "body_max_bytes",
    "textMaxChars": "text_max_chars",
    "jsonMaxBytes": "json_max_bytes",
    "jsonMaxDepth": "json_max_depth",
    "queuedTurnsMax": "queued_turns_max",
    "activeTurnsMaxPerCaller": "active_turns_max_per_caller",
    "conversationsCreatePerMinute": "conversations_create_per_minute",
    "streamsMaxPerCaller": "streams_max_per_caller",
    "eventsPageMax": "events_page_max",
    "conversationsPageMax": "conversations_page_max",
    "turnMaxSeconds": "turn_max_seconds",
    "turnDefaultSeconds": "turn_default_seconds",
    "turnRequestMaxSeconds": "turn_request_max_seconds",
    "streamMaxSeconds": "stream_max_seconds",
}


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


class RecordingStore(MemoryStore):
    """Keeps every non-empty append in commit order."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.appends: list[list[dict[str, Any]]] = []

    async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
        plan = await super().transact(conversation_id, need, step)
        if plan.append:
            self.appends.append(
                [json.loads(record_json(r.seq, r.data)) for r in plan.append]
            )
        return plan


def scripted(ids: Sequence[str]) -> Iterator[str]:
    yield from ids
    raise AssertionError("the fixture lists fewer ids than the server minted")


class Replay:
    """One fixture's server, fake app and clock."""

    def __init__(self, fixture: HttpFixture) -> None:
        self.fixture = fixture
        self.clock = ManualClock(fixture.clock)
        minted = scripted(fixture.ids)
        mint = lambda: next(minted)  # noqa: E731
        self.store = RecordingStore(
            clock=self.clock, notifier=(notifier := LocalNotifier(self.clock)), ids=mint
        )
        self.mode = "idle"
        app = fixture.app
        self.callers = (app.callers if app and app.callers else None) or CALLERS
        self.denied = set((app.denied_scopes if app else None) or [])
        caps = (app.capabilities if app else None) or {}
        options = fixture.settings
        values: dict[str, Any] = {}
        if options is not None:
            for key, value in (options.limits or {}).items():
                values[_LIMIT_NAMES[key]] = value
            if options.lease_ttl_ms is not None:
                values["lease_ttl_ms"] = options.lease_ttl_ms
            if options.cors is not None:
                values["cors"] = Cors(
                    origins=frozenset(options.cors.origins),
                    credentials=options.cors.credentials,
                )
        self.settings = Settings(**values)
        healthy = not (app is not None and app.healthy is False)

        async def authenticate(headers: Headers) -> Caller | None:
            value = headers.get("authorization")
            if value is None or not value.startswith("Bearer "):
                return None
            caller = self.callers.get(value.removeprefix("Bearer "))
            return None if caller is None else Caller(caller)

        async def scope_check(
            caller: str, scope: str, context: JsonObject | None
        ) -> bool:
            del caller, context
            return scope not in self.denied

        async def capabilities(caller: str, scope: str) -> Sequence[Capability]:
            return caps.get(scope, {}).get(caller, [])

        async def probe() -> bool:
            return healthy

        def summarize(action: CardAction, args: JsonObject) -> str:
            del args
            return action.label + "."

        intents = [
            Intent(
                name=i.name,
                scopes=i.scopes,
                needs_capability=i.needs_capability,
                max_seconds=i.max_seconds,
            )
            for i in (app.intents if app and app.intents else [])
        ]
        kinds = [
            CardKind(kind=k.kind, actions=tuple(k.actions), summarize=summarize)
            for k in (app.card_kinds if app and app.card_kinds else [])
        ]
        self.server = ChatServer(
            self.handle,
            authenticate=authenticate,
            scope_check=scope_check,
            intents=intents,
            card_kinds=kinds,
            capabilities=capabilities,
            health_probe=probe,
            settings=self.settings,
            store=self.store,
            notifier=notifier,
            clock=self.clock,
            ids=mint,
            recovery_sweep=False,
            cursor_wait_ms=0,
        )

    async def handle(self, turn: TurnInput, out: RunEmitter) -> None:
        del turn
        mode = self.mode
        if mode == "finish":
            return
        if mode == "dead":
            raise asyncio.CancelledError
        if mode == "steer":
            while True:
                await out.wait_send_now()
                await out.steer()
        await asyncio.Event().wait()

    async def seed(self) -> None:
        for seed in self.fixture.seed:
            if isinstance(seed.log, str):
                lines = (FIXTURES / seed.log).read_text(encoding="utf-8").splitlines()
                raw = [json.loads(line) for line in lines if line]
            else:
                raw = seed.log
            records = [EventRecord.model_validate(r) for r in raw]
            conv = seed.conversation
            await self.store.restore(
                conv.id,
                caller_id=conv.caller,
                scope=conv.scope,
                context=conv.context,
                created_at=conv.created_at,
                records=records,
            )

    async def move_clock(self, target: int) -> None:
        step = max(1, self.settings.lease_ttl_ms // 3)
        while self.clock.now_ms() < target:
            self.clock.set(min(target, self.clock.now_ms() + step))
            await settle()
        self.clock.set(target)
        await settle()

    async def exchange(self, exchange: Exchange, where: str) -> None:
        request = exchange.request
        path, _, query = request.path.partition("?")
        headers: list[tuple[bytes, bytes]] = []
        for name, value in request.headers.items():
            for line in [value] if isinstance(value, str) else value:
                headers.append((name.lower().encode(), line.encode()))
        if "body" in request.model_fields_set:
            body = json.dumps(
                request.body, separators=(",", ":"), ensure_ascii=False
            ).encode()
        elif request.body_text is not None:
            body = request.body_text.encode()
        elif request.body_base64 is not None:
            body = base64.b64decode(request.body_base64)
        else:
            body = b""
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": query.encode(),
            "headers": headers,
        }
        sent = False

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()
            raise AssertionError

        messages: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            messages.append(message)

        before = len(self.store.appends)
        await asyncio.wait_for(self.server(scope, receive, send), timeout=5)
        await settle()
        start = messages[0]
        assert start["type"] == "http.response.start", where
        got_headers: dict[str, list[str]] = {}
        for name, value in start["headers"]:
            got_headers.setdefault(name.decode().lower(), []).append(value.decode())
        payload = b"".join(m.get("body", b"") for m in messages[1:])
        expected = exchange.response
        context = f"{where}: {request.method} {request.path} -> {payload[:300]!r}"
        assert start["status"] == expected.status, context
        for name, value in expected.headers.items():
            assert got_headers.get(name.lower()) == [value], (
                context,
                name,
                got_headers,
            )
        for name in expected.absent_headers or []:
            assert name.lower() not in got_headers, (context, name)
        if expected.error is not None:
            error = json.loads(payload)
            assert error["code"] == expected.error, context
            assert isinstance(error["message"], str), context
            assert error["message"], context
        elif expected.body_text is not None:
            lines = payload.decode().split("\n")
            kept = [ln for ln in lines if not ln.startswith(("retry:", ":"))]
            text = "\n".join(kept)
            while "\n\n\n" in text:
                text = text.replace("\n\n\n", "\n\n")
            assert text.lstrip("\n") == expected.body_text, context
        elif "body" in expected.model_fields_set and expected.body is not None:
            assert json.loads(payload) == expected.body, context
        elif request.method != "HEAD" and expected.status == 204:
            assert payload == b"", context
        appended = self.store.appends[before:]
        assert appended == exchange.appended, (context, appended)

    async def run(self) -> None:
        await self.seed()
        async with self.server.running():
            await settle()
            for index, step in enumerate(self.fixture.steps):
                where = f"step {index}"
                if isinstance(step, ClockStep):
                    await self.move_clock(step.clock)
                elif isinstance(step, HandlerStep):
                    self.mode = step.handler
                else:
                    await self.exchange(step.exchange, where)


@pytest.mark.parametrize("path", FILES, ids=[p.stem for p in FILES])
def test_the_server_answers_every_http_fixture(path: Path) -> None:
    fixture = HttpFixture.model_validate_json(path.read_text(encoding="utf-8"))
    asyncio.run(Replay(fixture).run())
