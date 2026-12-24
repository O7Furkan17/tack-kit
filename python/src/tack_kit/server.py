"""The HTTP server: the routes of CONTRACT.md §7 and the stream of §8, as ASGI."""

import asyncio
import base64
import binascii
import json
import logging
import math
import re
import signal
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final, TypeVar, cast, overload

from pydantic import BaseModel

from tack_kit.api.request import (
    Headers,
    compact_size,
    parse_json,
    parse_query,
    read_body,
    single,
)
from tack_kit.api.routing import ID_PATTERN, Match, Route, match, strip_root
from tack_kit.api.sse import KEEPALIVE, record_frame, retry_block
from tack_kit.clock import Clock, SystemClock
from tack_kit.contract import (
    CONTRACT_VERSION,
    CardSource,
    IntentSource,
    TextSource,
)
from tack_kit.contract.rest import (
    AnswerCard,
    CancelResult,
    Capability,
    CapabilityList,
    Conversation,
    ConversationList,
    CreateConversation,
    EmptyBody,
    Health,
    SendNowResult,
    SubmitIntent,
    SubmitTurn,
    TurnAccepted,
)
from tack_kit.contract.wire import JsonObject
from tack_kit.errors import TackKitError, error_body
from tack_kit.hooks import (
    Authenticate,
    Caller,
    CapabilityProvider,
    CardKind,
    HealthProbe,
    Intent,
    ScopeCheck,
)
from tack_kit.ids import Uuid7Ids
from tack_kit.log.canonical import answer_meaning, intent_meaning, text_meaning
from tack_kit.log.kernel import (
    Accept,
    Accepted,
    Archive,
    Cancelled,
    Plan,
    Recover,
    Refused,
    SentNow,
)
from tack_kit.log.serialize import record_json
from tack_kit.settings import Settings
from tack_kit.store import (
    ConversationRow,
    CreateLimitedError,
    LocalNotifier,
    MemoryStore,
    Notifier,
    Store,
)
from tack_kit.store.base import is_due
from tack_kit.turns.handler import TurnHandler
from tack_kit.turns.service import TurnService

logger = logging.getLogger("tack_kit.server")

Scope = dict[str, Any]
_M = TypeVar("_M", bound=BaseModel)
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]

_VERSION_RE: Final = re.compile(
    r"(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})"
)
_SCOPE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_QUERY: Final[dict[str, re.Pattern[str]]] = {
    "scope": _SCOPE,
    "archived": re.compile(r"true|false"),
    "limit": re.compile(r"[1-9][0-9]{0,3}"),
    "cursor": re.compile(r"(?s).{1,512}"),
    "after": re.compile(r"0|[1-9][0-9]{0,15}"),
    "before": re.compile(r"[1-9][0-9]{0,15}"),
    "turns": re.compile(r"[1-9][0-9]{0,15}"),
}
_MAX_SAFE: Final = 2**53 - 1
_ALLOW_HEADERS: Final = "Authorization, Content-Type, Last-Event-ID, Tack-Kit-Contract"
_EXPOSE_HEADERS: Final = "Tack-Kit-Contract, Retry-After"
_CORS_MAX_AGE: Final = "600"
_HOST_POLL_SECONDS: Final = 0.25
_RETRY_MS: Final = 3000
_TAIL_TURNS: Final = 20
_KEEPALIVE_MS: Final = 15_000
_ID_ERRORS: Final = {
    "{id}": "conversation_not_found",
    "{turnId}": "turn_not_found",
    "{cardId}": "card_not_found",
}
_PER_CALLER: Final = (
    ("active_turns_max_per_caller", "activeTurnsMaxPerCaller"),
    ("conversations_create_per_minute", "conversationsCreatePerMinute"),
    ("streams_max_per_caller", "streamsMaxPerCaller"),
)


class _Reply(Exception):  # noqa: N818 - it carries success answers too
    """An HTTP answer, raised to end a request: a status, headers and a body."""

    def __init__(
        self,
        status: int,
        body: bytes = b"",
        headers: Sequence[tuple[str, str]] = (),
        *,
        preflight: bool = False,
    ) -> None:
        super().__init__(status)
        self.status = status
        self.body = body
        self.headers = list(headers)
        self.preflight = preflight


@overload
def _seq_param(request: "_Request", name: str, default: int) -> int: ...
@overload
def _seq_param(request: "_Request", name: str, default: None) -> int | None: ...
def _seq_param(request: "_Request", name: str, default: int | None) -> int | None:
    raw = request.query.get(name)
    if raw is None:
        return default
    value = int(raw)
    if value > _MAX_SAFE:
        raise _error("invalid_request")
    return value


def _json_bool(value: bool) -> bytes:
    return b"true" if value else b"false"


def _error(code: str, headers: Sequence[tuple[str, str]] = ()) -> _Reply:
    error = TackKitError(code)
    return _Reply(
        error.status,
        error_body(error).model_dump_json().encode(),
        [("Content-Type", "application/json"), *headers],
    )


def _json(status: int, model: BaseModel) -> _Reply:
    return _Reply(
        status, model.model_dump_json().encode(), [("Content-Type", "application/json")]
    )


def _negotiate(value: str | None) -> str | None:
    """The version to answer in, or None for a malformed or incompatible one."""
    if value is None:
        return CONTRACT_VERSION
    found = _VERSION_RE.fullmatch(value)
    if found is None:
        return None
    major, minor, _ = CONTRACT_VERSION.split(".")
    if (found.group(1), found.group(2)) != (major, minor):
        return None
    return CONTRACT_VERSION


def _conversation(row: ConversationRow) -> Conversation:
    return Conversation(
        id=row.id,
        scope=row.scope,
        title=row.title,
        context=row.context,
        archived=row.state.archived,
        last_seq=row.state.last_seq,
        open_run_seq=row.open_run_seq,
        created_at=row.created_at,
        last_active_at=row.last_active_at,
    )


def _encode_cursor(scope: str | None, archived: bool, row: ConversationRow) -> str:
    raw = json.dumps([scope, archived, row.last_active_at, row.id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str, scope: str | None, archived: bool) -> tuple[int, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        value = json.loads(raw)
    except (binascii.Error, ValueError):
        raise _error("invalid_request") from None
    if (
        not isinstance(value, list)
        or len(cast("list[object]", value)) != 4
        or value[0] != scope
        or value[1] is not archived
        or not isinstance(value[2], int)
        or not isinstance(value[3], str)
    ):
        raise _error("invalid_request")
    return value[2], value[3]


async def _allow_all(caller_id: str, scope: str, context: JsonObject | None) -> bool:
    del caller_id, scope, context
    return True


async def _no_capabilities(caller_id: str, scope: str) -> Sequence[Capability]:
    del caller_id, scope
    return ()


async def _healthy() -> bool:
    return True


@dataclass
class _Request:
    method: str
    route: Route
    ids: dict[str, str]
    headers: Headers
    query: dict[str, str]
    caller: Caller
    receive: Receive
    send: Send
    cors: list[tuple[str, str]]


class ChatServer:
    """A chat server: run it as an ASGI app, for example `uvicorn app:server`.

    The server keeps its conversations in `store`. It serves requests while
    `running()` is entered; an ASGI server enters it through the lifespan
    protocol. Outside it, a request that passes the route and version checks
    answers `503 unavailable`.

    Args:
        handler: Answers each turn.
        authenticate: Reads the caller from a request.
        scope_check: Whether a caller may use a scope; every scope by default.
        intents: The intents the client can start (CONTRACT.md §7.4).
        card_kinds: The kinds of card a user can answer.
        capabilities: What `GET /capabilities` lists; nothing by default.
        health_probe: Whether the app can serve; always by default.
        settings: Limits and timing.
        store: Where conversations are kept; in memory by default.
        notifier: Wakes streams when `store` commits; required with `store` and
            ignored without it.
        clock: The server's clock, and the default store's. Defaults to the
            clock of `store`, else the system clock.
        ids: Mints every id; UUIDv7 by default.
        recovery_sweep: Whether to end stranded runs in the background; off,
            recovery runs only when a request touches the conversation.
        cursor_wait_ms: How long a cursor above the log waits for it (§7.6).

    Raises:
        ValueError: `store` is given without `notifier`.
    """

    def __init__(
        self,
        handler: TurnHandler,
        *,
        authenticate: Authenticate,
        scope_check: ScopeCheck | None = None,
        intents: Sequence[Intent] = (),
        card_kinds: Sequence[CardKind] = (),
        capabilities: CapabilityProvider | None = None,
        health_probe: HealthProbe | None = None,
        settings: Settings | None = None,
        store: Store | None = None,
        notifier: Notifier | None = None,
        clock: Clock | None = None,
        ids: Callable[[], str] | None = None,
        recovery_sweep: bool = True,
        cursor_wait_ms: int = 2_000,
    ) -> None:
        self._settings = settings or Settings()
        self._clock = clock or (store.clock if store is not None else SystemClock())
        mint = ids or Uuid7Ids(self._clock)
        if store is None:
            notifier = LocalNotifier(self._clock)
            store = MemoryStore(clock=self._clock, notifier=notifier, ids=mint)
        elif notifier is None:
            raise ValueError("a store needs the notifier it publishes to")
        self._store = store
        self._notifier = notifier
        self._authenticate = authenticate
        self._scope_check = scope_check or _allow_all
        self._intents = {intent.name: intent for intent in intents}
        self._card_kinds = {kind.kind: kind for kind in card_kinds}
        self._capabilities_hook = capabilities or _no_capabilities
        self._health_probe = health_probe or _healthy
        self._cursor_wait_ms = cursor_wait_ms
        self._service = TurnService(
            store,
            handler,
            clock=self._clock,
            settings=self._settings,
            ids=mint,
            sweep=recovery_sweep,
        )
        self._ready = False
        self._live: set[Callable[[], None]] = set()
        self._streams: dict[str, int] = {}

    @property
    def store(self) -> Store:
        """Where the conversations are kept."""
        return self._store

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        """Serve requests and run handlers while the block runs.

        On exit, open streams close and handlers are cancelled. Under uvicorn,
        a shutdown signal also drains the server (see `drain`), so open
        streams do not hold the shutdown.
        """
        off = [
            key for name, key in _PER_CALLER if getattr(self._settings, name) is None
        ]
        if off:
            logger.warning(
                "per-caller limits are off: %s. Nothing bounds one caller on them; "
                "set them in Settings before serving untrusted users.",
                ", ".join(off),
            )
        async with self._service.running():
            self._ready = True
            watcher = asyncio.create_task(self._watch_host())
            try:
                yield
            finally:
                watcher.cancel()
                self.drain()

    def drain(self) -> None:
        """Stop serving: new requests answer `503 unavailable`, open streams close.

        Clients then reconnect to another instance. Call it when the host
        server begins a graceful shutdown; under uvicorn `running` calls it on
        the shutdown signal.
        """
        self._ready = False
        for stop in list(self._live):
            stop()

    async def _watch_host(self) -> None:
        # uvicorn waits for open responses before its lifespan shutdown, so a
        # stream would hold it forever; its SIGTERM handler is a bound method
        # of the server, whose `should_exit` tells the shutdown has begun.
        while True:
            host = getattr(signal.getsignal(signal.SIGTERM), "__self__", None)
            if getattr(host, "should_exit", False) is True:
                self.drain()
                return
            await asyncio.sleep(_HOST_POLL_SECONDS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """The ASGI entry point."""
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
        elif scope["type"] == "http":
            await self._http(scope, receive, send)

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        message = await receive()
        if message["type"] != "lifespan.startup":
            return
        context = self.running()
        try:
            await context.__aenter__()
        except Exception as error:
            await send({"type": "lifespan.startup.failed", "message": str(error)})
            return
        await send({"type": "lifespan.startup.complete"})
        message = await receive()
        await context.__aexit__(None, None, None)
        if message["type"] == "lifespan.shutdown":
            await send({"type": "lifespan.shutdown.complete"})

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        method = cast("str", scope["method"])
        headers = Headers(scope["headers"])
        version = CONTRACT_VERSION
        cors: list[tuple[str, str]] = []
        try:
            raw = cast("bytes | None", scope.get("raw_path"))
            path = raw.decode("latin-1").split("?", 1)[0] if raw else scope["path"]
            found = match(strip_root(path, cast("str", scope.get("root_path", ""))))
            if found is None:
                raise _error("not_found")
            cors = self._cors(headers)
            if method == "OPTIONS":
                raise self._preflight(found, headers)
            route = found.route(method)
            if route is None:
                raise _error("method_not_allowed", [("Allow", found.allow)])
            if route.name != "health":
                try:
                    requested = single(headers, "tack-kit-contract")
                except ValueError:
                    requested = "!"
                negotiated = _negotiate(requested)
                if negotiated is None:
                    raise _error("contract_unsupported")
                version = negotiated
            if not self._ready:
                raise _error("unavailable", [("Retry-After", "1")])
            query_raw = cast("bytes", scope.get("query_string", b""))
            if route.name == "health":
                parse_query(query_raw, {})
                await self._health()
            caller = await self._authenticate(headers)
            if caller is None:
                raise _error("unauthorized")
            ids = dict(found.ids)
            for name, value in found.ids:
                if ID_PATTERN.fullmatch(value) is None:
                    raise _error(_ID_ERRORS[name])
            query = parse_query(query_raw, {name: _QUERY[name] for name in route.query})
            request = _Request(
                method, route, ids, headers, query, caller, receive, send, cors
            )
            await getattr(self, "_" + route.name)(request)
        except _Reply as reply:
            await self._write(send, method, reply, version, cors)
        except TackKitError as error:
            await self._write(send, method, _error(error.code), version, cors)
        except ConnectionError:
            return
        except Exception:
            logger.exception("a request failed")
            await self._write(send, method, _error("internal"), version, cors)

    def _cors(self, headers: Headers) -> list[tuple[str, str]]:
        cors = self._settings.cors
        if cors is None:
            return []
        origin = headers.get("origin")
        if origin is None or origin not in cors.origins:
            return [("Vary", "Origin")]
        allowed = [
            ("Access-Control-Allow-Origin", origin),
            ("Vary", "Origin"),
            ("Access-Control-Expose-Headers", _EXPOSE_HEADERS),
        ]
        if cors.credentials:
            allowed.append(("Access-Control-Allow-Credentials", "true"))
        return allowed

    def _preflight(self, found: Match, headers: Headers) -> _Reply:
        cors = self._settings.cors
        origin = headers.get("origin")
        wanted = headers.get("access-control-request-method")
        if (
            cors is None
            or origin is None
            or origin not in cors.origins
            or wanted is None
            or found.route(wanted) is None
        ):
            return _error("method_not_allowed", [("Allow", found.allow)])
        return _Reply(
            204,
            headers=[
                ("Access-Control-Allow-Methods", "GET, POST"),
                ("Access-Control-Allow-Headers", _ALLOW_HEADERS),
                ("Access-Control-Max-Age", _CORS_MAX_AGE),
            ],
            preflight=True,
        )

    async def _write(
        self,
        send: Send,
        method: str,
        reply: _Reply,
        version: str,
        cors: list[tuple[str, str]],
    ) -> None:
        headers = [*reply.headers, ("Tack-Kit-Contract", version)]
        allows_origin = any(n == "Access-Control-Allow-Origin" for n, _ in cors)
        if allows_origin and reply.status == 405 and method == "OPTIONS":
            headers += [(n, v) for n, v in cors if n == "Vary"]
        elif reply.preflight:
            origin = [(n, v) for n, v in cors if n != "Access-Control-Expose-Headers"]
            headers += origin
        else:
            headers += cors
        if reply.status == 413:
            # The rest of the body is never read, so the connection cannot be reused.
            headers.append(("Connection", "close"))
        body = b"" if method == "HEAD" else reply.body
        await send(
            {
                "type": "http.response.start",
                "status": reply.status,
                "headers": [(n.lower().encode(), v.encode()) for n, v in headers],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def _body(self, request: _Request, model: type[_M]) -> _M:
        body = await read_body(
            request.receive, request.headers, self._settings.body_max_bytes
        )
        return parse_json(body, model, self._settings.json_max_depth)

    def _check_json(self, *values: JsonObject | None) -> None:
        for value in values:
            if (
                value is not None
                and compact_size(value) > self._settings.json_max_bytes
            ):
                raise _error("invalid_request")

    def _check_seconds(self, requested: int | None) -> None:
        if requested is None:
            return
        limit = self._settings.turn_request_max_seconds
        if limit is None or requested > limit:
            raise _error("invalid_request")

    async def _check_scope(
        self, caller: Caller, scope: str, context: JsonObject | None
    ) -> None:
        if not await self._scope_check(caller.id, scope, context):
            raise _error("scope_not_found")

    async def _row(self, request: _Request) -> ConversationRow:
        row = await self._store.get_conversation(request.ids["{id}"], request.caller.id)
        if row is None:
            raise _error("conversation_not_found")
        return row

    async def _health(self) -> None:
        if not await self._health_probe():
            raise _error("unavailable")
        health = Health(
            status="ok", contract=CONTRACT_VERSION, limits=self._settings.limits()
        )
        raise _json(200, health)

    async def _create(self, request: _Request) -> None:
        body = await self._body(request, CreateConversation)
        self._check_json(body.context)
        await self._check_scope(request.caller, body.scope, body.context)
        try:
            row = await self._store.create_conversation(
                request.caller.id,
                body.scope,
                body.context,
                per_minute=self._settings.conversations_create_per_minute,
            )
        except CreateLimitedError as limited:
            raise self._limited(limited) from None
        raise _json(201, _conversation(row))

    async def _get_or_create_current(self, request: _Request) -> None:
        body = await self._body(request, CreateConversation)
        self._check_json(body.context)
        await self._check_scope(request.caller, body.scope, body.context)
        try:
            row, created = await self._store.get_or_create_current(
                request.caller.id,
                body.scope,
                body.context,
                per_minute=self._settings.conversations_create_per_minute,
            )
        except CreateLimitedError as limited:
            raise self._limited(limited) from None
        raise _json(201 if created else 200, _conversation(row))

    @staticmethod
    def _limited(limited: CreateLimitedError) -> _Reply:
        seconds = max(1, math.ceil(limited.retry_after_ms / 1000))
        return _error("rate_limited", [("Retry-After", str(seconds))])

    async def _find_current(self, request: _Request) -> None:
        scope = request.query.get("scope")
        if scope is None:
            raise _error("invalid_request")
        await self._check_scope(request.caller, scope, None)
        row = await self._store.find_current(request.caller.id, scope)
        if row is None:
            raise _error("conversation_not_found")
        raise _json(200, _conversation(row))

    async def _list(self, request: _Request) -> None:
        scope = request.query.get("scope")
        archived = request.query.get("archived") == "true"
        cursor = request.query.get("cursor")
        after = None if cursor is None else _decode_cursor(cursor, scope, archived)
        if scope is not None:
            await self._check_scope(request.caller, scope, None)
        limit = min(
            int(request.query.get("limit", self._settings.conversations_page_default)),
            self._settings.conversations_page_max,
        )
        rows = list(
            await self._store.list_conversations(
                request.caller.id,
                scope=scope,
                archived=archived,
                after=after,
                limit=limit + 1,
            )
        )
        more = len(rows) > limit
        rows = rows[:limit]
        shown = rows
        if scope is None:
            allowed: dict[str, bool] = {}
            for row in rows:
                if row.scope not in allowed:
                    allowed[row.scope] = await self._scope_check(
                        request.caller.id, row.scope, None
                    )
            shown = [row for row in rows if allowed[row.scope]]
        page = ConversationList(
            conversations=[_conversation(row) for row in shown],
            next_cursor=_encode_cursor(scope, archived, rows[-1]) if more else None,
        )
        raise _json(200, page)

    async def _recovered(self, request: _Request) -> ConversationRow:
        # A read writes the recovery that is due, so the log it returns is current.
        row = await self._row(request)
        if is_due(row.state, self._clock.now_ms()):
            await self._service.command(row.id, Recover())
            row = await self._row(request)
        return row

    async def _get(self, request: _Request) -> None:
        raise _json(200, _conversation(await self._recovered(request)))

    async def _archive(self, request: _Request) -> None:
        await self._body(request, EmptyBody)
        row = await self._row(request)
        await self._service.command(row.id, Archive())
        raise _json(200, _conversation(await self._row(request)))

    async def _accept(
        self, request: _Request, row: ConversationRow, cmd: Accept
    ) -> None:
        plan = await self._service.command(row.id, cmd)
        result = plan.result
        if isinstance(result, Refused):
            raise _error(result.code)
        assert isinstance(result, Accepted)
        accepted = TurnAccepted(
            turn_id=result.turn_id, status=result.status, created=result.created
        )
        raise _json(202 if result.created else 200, accepted)

    def _seconds(self, requested: int | None, app: int | None = None) -> int:
        seconds = requested if requested is not None else app
        if seconds is None:
            seconds = self._settings.turn_seconds_default
        if app is not None:
            seconds = min(seconds, app)
        return min(seconds, self._settings.turn_max_seconds)

    async def _submit_text(self, request: _Request) -> None:
        body = await self._body(request, SubmitTurn)
        if len(body.text) > self._settings.text_max_chars:
            raise _error("invalid_request")
        self._check_json(body.page_context)
        self._check_seconds(body.max_seconds)
        row = await self._row(request)
        info = TextSource(
            client_turn_id=body.client_turn_id,
            max_seconds=self._seconds(body.max_seconds),
        )
        cmd = Accept(
            request.caller.id,
            info,
            meaning_hash=text_meaning(body.text, body.max_seconds),
            text=body.text,
            page_context=body.page_context,
            requested_seconds=body.max_seconds,
        )
        await self._accept(request, row, cmd)

    async def _submit_intent(self, request: _Request) -> None:
        body = await self._body(request, SubmitIntent)
        self._check_json(body.args, body.page_context)
        self._check_seconds(body.max_seconds)
        row = await self._row(request)
        intent = self._intents.get(body.intent)
        listed = await self._capabilities_hook(request.caller.id, row.scope)
        naming = [c for c in listed if c.intent == body.intent]
        refusal: Any = None
        accepted_here = intent is not None and (
            not intent.needs_capability
            and (intent.scopes == "*" or row.scope in intent.scopes)
        )
        if not (naming or accepted_here):
            refusal = "intent_unknown"
        elif (
            intent is not None
            and intent.check_args is not None
            and not intent.check_args(body.args or {})
        ):
            refusal = "invalid_args"
        wanted = intent_meaning(body.intent, body.args)
        label = next(
            (c.label for c in naming if intent_meaning(c.intent, c.args) == wanted),
            naming[0].label if naming else None,
        )
        info = IntentSource(
            client_turn_id=body.client_turn_id,
            intent=body.intent,
            label=label,
            max_seconds=self._seconds(
                body.max_seconds, intent.max_seconds if intent else None
            ),
        )
        cmd = Accept(
            request.caller.id,
            info,
            meaning_hash=intent_meaning(body.intent, body.args, body.max_seconds),
            args=body.args,
            page_context=body.page_context,
            refusal=refusal,
            requested_seconds=body.max_seconds,
        )
        await self._accept(request, row, cmd)

    async def _answer_card(self, request: _Request) -> None:
        body = await self._body(request, AnswerCard)
        self._check_json(body.args, body.page_context)
        self._check_seconds(body.max_seconds)
        row = await self._row(request)
        card_id = request.ids["{cardId}"]
        card = await self._store.get_card(row.id, card_id)
        kind = None if card is None else self._card_kinds.get(card.kind)
        refusal: Any = None
        summary = None
        if card is not None and kind is not None:
            args = body.args or {}
            if kind.check_args is not None and not kind.check_args(body.action, args):
                refusal = "invalid_args"
            action = next((a for a in card.opened.actions if a.id == body.action), None)
            if action is not None and kind.summarize is not None:
                summary = kind.summarize(action, args)
        info = CardSource(
            client_turn_id=body.client_turn_id,
            card_id=card_id,
            action=body.action,
            max_seconds=self._seconds(body.max_seconds),
        )
        cmd = Accept(
            request.caller.id,
            info,
            meaning_hash=answer_meaning(
                card_id, body.action, body.args, body.max_seconds
            ),
            args=body.args,
            page_context=body.page_context,
            refusal=refusal,
            summary=summary,
            requested_seconds=body.max_seconds,
        )
        await self._accept(request, row, cmd)

    async def _cancel(self, request: _Request) -> None:
        await self._body(request, EmptyBody)
        row = await self._row(request)
        turn_id = request.ids["{turnId}"]
        plan = await self._service.cancel(row.id, request.caller.id, turn_id)
        result = self._outcome(plan)
        assert isinstance(result, Cancelled)
        raise _json(200, CancelResult(turn_id=turn_id, status=result.status))

    async def _send_now(self, request: _Request) -> None:
        await self._body(request, EmptyBody)
        row = await self._row(request)
        turn_id = request.ids["{turnId}"]
        plan = await self._service.send_now(row.id, turn_id)
        result = self._outcome(plan)
        assert isinstance(result, SentNow)
        raise _json(200, SendNowResult(turn_id=turn_id, status=result.status))

    @staticmethod
    def _outcome(plan: Plan) -> object:
        if isinstance(plan.result, Refused):
            raise _error(plan.result.code)
        return plan.result

    async def _wait_for(self, conversation_id: str, cursor: int) -> int | None:
        """The log's `lastSeq` once it reaches the cursor, or None after the wait."""
        deadline = self._clock.now_ms() + self._cursor_wait_ms
        while True:
            seen = self._notifier.generation(conversation_id)
            page = await self._store.read_log(conversation_id, cursor, 0)
            if page is None:
                raise _error("conversation_not_found")
            if page.last_seq >= cursor:
                return page.last_seq
            if self._clock.now_ms() >= deadline:
                return None
            await self._notifier.wait(conversation_id, seen, deadline)

    async def _events(self, request: _Request) -> None:
        after = _seq_param(request, "after", 0)
        before = _seq_param(request, "before", None)
        row = await self._recovered(request)
        limit = self._page_limit(request)
        if after > row.state.last_seq and await self._wait_for(row.id, after) is None:
            raise _error("cursor_ahead")
        page = await self._store.read_log(row.id, after, limit, before)
        if page is None:
            raise _error("conversation_not_found")
        body = b'{"events":[%b],"hasMore":%b,"lastSeq":%d,"archived":%b}' % (
            b",".join(record_json(r.seq, r.data) for r in page.records),
            _json_bool(page.has_more),
            page.last_seq,
            _json_bool(page.archived),
        )
        raise _Reply(200, body, [("Content-Type", "application/json")])

    async def _tail(self, request: _Request) -> None:
        turns = _seq_param(request, "turns", _TAIL_TURNS)
        before = _seq_param(request, "before", None)
        row = await self._recovered(request)
        page = await self._store.read_tail(
            row.id, turns, before, self._page_limit(request)
        )
        if page is None:
            raise _error("conversation_not_found")
        body = b'{"from":%d,"events":[%b],"hasMore":%b,"lastSeq":%d,"archived":%b}' % (
            page.start,
            b",".join(record_json(r.seq, r.data) for r in page.records),
            _json_bool(page.has_more),
            page.last_seq,
            _json_bool(page.archived),
        )
        raise _Reply(200, body, [("Content-Type", "application/json")])

    def _page_limit(self, request: _Request) -> int:
        return min(
            int(request.query.get("limit", self._settings.events_page_default)),
            self._settings.events_page_max,
        )

    async def _capabilities(self, request: _Request) -> None:
        scope = request.query.get("scope")
        if scope is None:
            raise _error("invalid_request")
        await self._check_scope(request.caller, scope, None)
        listed = await self._capabilities_hook(request.caller.id, scope)
        raise _json(200, CapabilityList(capabilities=list(listed)))

    async def _stream(self, request: _Request) -> None:
        after = int(request.query.get("after", "0"))
        try:
            last_event = single(request.headers, "last-event-id")
        except ValueError:
            raise _error("invalid_request") from None
        cursor = after
        if last_event is not None:
            if _QUERY["after"].fullmatch(last_event) is None:
                raise _error("invalid_request")
            cursor = max(cursor, int(last_event))
        if cursor > _MAX_SAFE:
            raise _error("invalid_request")
        row = await self._recovered(request)
        if cursor > row.state.last_seq and await self._wait_for(row.id, cursor) is None:
            raise _error("cursor_ahead")
        caller = request.caller.id
        cap = self._settings.streams_max_per_caller
        if cap is not None and self._streams.get(caller, 0) >= cap:
            raise _error("rate_limited")
        self._streams[caller] = self._streams.get(caller, 0) + 1
        try:
            await self._serve_stream(request, row.id, cursor)
        finally:
            self._streams[caller] -= 1
            if not self._streams[caller]:
                del self._streams[caller]

    async def _serve_stream(
        self, request: _Request, conversation_id: str, cursor: int
    ) -> None:
        send = request.send
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream; charset=utf-8"),
                    (b"cache-control", b"no-cache, no-transform"),
                    (b"x-accel-buffering", b"no"),
                    (b"tack-kit-contract", CONTRACT_VERSION.encode()),
                    *[(n.lower().encode(), v.encode()) for n, v in request.cors],
                ],
            }
        )
        task = asyncio.current_task()
        assert task is not None
        gone = False
        stopped = False

        def stop() -> None:
            # Cancelling the loop's one wait is cheaper than racing it per record.
            nonlocal stopped
            if not stopped:
                stopped = True
                task.cancel()

        async def listen() -> None:
            nonlocal gone
            while (await request.receive())["type"] != "http.disconnect":
                pass
            gone = True
            stop()

        listener = asyncio.create_task(listen())
        self._live.add(stop)
        now = self._clock.now_ms()
        close_at = now + self._settings.stream_max_seconds * 1000
        expiry = request.caller.expires_at_ms
        if expiry is not None:
            close_at = min(close_at, expiry)
        written = now

        async def write(body: bytes) -> None:
            # A reader that stops reading blocks `send`; it still loses the
            # stream, and its slot, at the lifetime.
            left = max(close_at - self._clock.now_ms(), 0) / 1000
            message = {"type": "http.response.body", "body": body, "more_body": True}
            await asyncio.wait_for(send(message), left)

        try:
            # Proxies such as Node's pass the head on with the first body
            # bytes, so an idle stream would look unopened until a keepalive.
            await write(retry_block(_RETRY_MS))
            while True:
                seen = self._notifier.generation(conversation_id)
                page = await self._store.read_log(
                    conversation_id, cursor, self._settings.events_page_max
                )
                if page is None:
                    break
                if page.records:
                    frames = b"".join(record_frame(r.seq, r.data) for r in page.records)
                    await write(frames)
                    cursor = page.records[-1].seq
                    written = self._clock.now_ms()
                if page.archived and cursor >= page.last_seq:
                    break
                if page.has_more:
                    continue
                now = self._clock.now_ms()
                if now >= close_at:
                    break
                keepalive_at = written + _KEEPALIVE_MS
                if now >= keepalive_at:
                    await write(KEEPALIVE)
                    written = now
                    continue
                await self._notifier.wait(
                    conversation_id, seen, min(close_at, keepalive_at)
                )
        except asyncio.CancelledError:
            if not stopped:
                raise
            task.uncancel()
        except TimeoutError:
            gone = True
        finally:
            listener.cancel()
            self._live.discard(stop)
        if not gone:
            await send({"type": "http.response.body", "body": b""})
