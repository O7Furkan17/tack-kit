"""HTTP fixtures: what a server answers and appends, written out as data.

Expected responses and records are written by hand, so a server is checked against
the contract, not against its own output (CONTRACT.md §10).
"""

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from pydantic.alias_generators import to_camel

from tack_kit.contract.cards import (
    AnsweredCard,
    CardAction,
    CardContent,
    OpenCard,
)
from tack_kit.contract.custom import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    ConversationArchivedValue,
    TurnDequeuedValue,
    TurnQueuedValue,
    TurnSentNowValue,
)
from tack_kit.contract.events import (
    ActivitySnapshot,
    ChatEvent,
    Custom,
    EventRecord,
    RunError,
    RunErrorInfo,
    RunErrorMeta,
    RunFinished,
    RunOutcome,
    RunStarted,
    RunStartedMeta,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
)
from tack_kit.contract.rest import Capability
from tack_kit.contract.runs import (
    CardSource,
    IntentSource,
    RunInfo,
    ServerSource,
    TextSource,
)
from tack_kit.contract.wire import CONTRACT_VERSION, TurnSeconds

HTTP_SUFFIX: Final = ".json"
"""The file suffix of an HTTP fixture."""


class _Format(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        frozen=True,
    )


class Cors(_Format):
    """The CORS allowlist of the server (CONTRACT.md §7.10)."""

    origins: list[str]
    credentials: bool


class Settings(_Format):
    """The server settings a fixture changes."""

    limits: dict[str, int] | None = None
    lease_ttl_ms: int | None = None
    cors: Cors | None = None


class Intent(_Format):
    """An intent the fake app registers.

    Attributes:
        scopes: Where it is accepted without a capability; `"*"` is everywhere.
        needs_capability: Only a listed capability makes it visible (§2.9 rule 5).
    """

    name: str
    scopes: list[str] | Literal["*"]
    needs_capability: bool
    max_seconds: TurnSeconds | None = None


class CardKind(_Format):
    """A card kind the fake app registers. Its `args` check accepts everything."""

    kind: str
    actions: list[CardAction]


class App(_Format):
    """The fake app a fixture's server runs.

    Attributes:
        callers: The caller id by bearer token; `tok-alice` and `tok-bob` by default.
        card_kinds: An answer's summary is the action's label and a full stop.
        title: What the title hook returns.
    """

    callers: dict[str, str] | None = None
    denied_scopes: list[str] | None = None
    intents: list[Intent] | None = None
    capabilities: dict[str, dict[str, list[Capability]]] | None = None
    card_kinds: list[CardKind] | None = None
    title: str | None = None
    healthy: bool | None = None


class SeedConversation(_Format):
    """A conversation that exists before the first step."""

    id: str
    scope: str
    caller: str
    created_at: int
    context: dict[str, JsonValue] | None = None
    archived: bool | None = None


class Seed(_Format):
    """A seeded conversation and its committed log.

    An open run in it has no handler, and its lease expired before the first step.
    `log` is a `valid/<name>.records.jsonl` path or the records.
    """

    conversation: SeedConversation
    log: str | list[dict[str, JsonValue]]


class Request(_Format):
    """One request, sent exactly as written, with at most one kind of body."""

    method: str
    path: str
    headers: dict[str, str | list[str]]
    body: JsonValue = None
    body_text: str | None = None
    body_base64: str | None = None

    @model_validator(mode="after")
    def _one_body(self) -> "Request":
        bodies = self.model_fields_set & {"body", "body_text", "body_base64"}
        if len(bodies) > 1:
            raise ValueError("a request has at most one body")
        return self


class Response(_Format):
    """The response a server must give.

    Attributes:
        error: The code of an error body; any safe `message` matches.
        body_text: A stream body without `retry:` and comment lines.
    """

    status: int
    headers: dict[str, str]
    absent_headers: list[str] | None = None
    body: JsonValue = None
    error: str | None = None
    body_text: str | None = None


class Exchange(_Format):
    """A request, its response and the appends it committed, in commit order."""

    request: Request
    response: Response
    appended: list[Annotated[list[dict[str, JsonValue]], Field(min_length=1)]]


class ClockStep(_Format):
    """Moves the scripted clock forward."""

    clock: int


class HandlerStep(_Format):
    """Sets what each handler dispatched from now on does.

    `idle` blocks and keeps its lease, `dead` never writes or heartbeats, `finish`
    ends its run at once, and `steer` is `idle` but takes sent turns when asked.
    """

    handler: Literal["idle", "dead", "finish", "steer"]


class ExchangeStep(_Format):
    """One exchange."""

    exchange: Exchange


class HttpFixture(_Format):
    """One HTTP fixture file.

    Attributes:
        rules: The CONTRACT.md sections it pins.
        ids: The ids the server mints, in the order they first appear.
        clock: Where the scripted clock starts, in ms.
    """

    description: str
    rules: list[str]
    settings: Settings | None = None
    app: App | None = None
    ids: list[str]
    clock: int
    seed: list[Seed]
    steps: list[ClockStep | HandlerStep | ExchangeStep]


Json = Any
"""A JSON value as written to a fixture."""

ValidLog = Callable[[str], list[EventRecord]]
"""Returns the records of a valid log by its name."""

_Append = tuple[int, Sequence[ChatEvent]]


@dataclass(frozen=True)
class _Text:
    text: str


@dataclass(frozen=True)
class _Base64:
    data: str


_T: Final = 1_764_000_000_000
_V: Final = CONTRACT_VERSION
_ALICE: Final = "tok-alice"
_BOB: Final = "tok-bob"
_NONE: Final = object()

# chr() keeps an escape an editor could rewrite out of this file.
_BS: Final = chr(92)
_E_ACUTE: Final = chr(0xE9)
_GRIN: Final = chr(0x1F600)

_LIMITS: Final[dict[str, Json]] = {
    "bodyMaxBytes": 65536,
    "textMaxChars": 4000,
    "jsonMaxBytes": 16384,
    "jsonMaxDepth": 32,
    "queuedTurnsMax": 5,
    "eventsPageMax": 500,
    "conversationsPageMax": 100,
    "turnMaxSeconds": 7200,
    "turnDefaultSeconds": 600,
    "streamMaxSeconds": 300,
}

# `turnDefaultSeconds`.
_SECONDS: Final = 600

_SAVE: Final = [
    CardAction(id="no", label="Not now", role="dismiss"),
    CardAction(id="yes", label="Save summary", role="primary"),
]
_SAVE_DATA: Final[dict[str, JsonValue]] = {"title": "Save the summary?"}
_SAVE_KIND: Final[dict[str, Json]] = {
    "kind": "confirm",
    "actions": [action.model_dump(mode="json") for action in _SAVE],
}


def _started(conv: str, turn: str, info: RunInfo) -> RunStarted:
    return RunStarted(
        timestamp=0, thread_id=conv, run_id=turn, metadata=RunStartedMeta(tack_kit=info)
    )


def _finished(
    conv: str, turn: str, outcome: Literal["success", "cancelled"] = "success"
) -> RunFinished:
    return RunFinished(
        timestamp=0, thread_id=conv, run_id=turn, outcome=RunOutcome(type=outcome)
    )


def _error(code: str, message: str) -> RunError:
    return RunError(
        timestamp=0,
        code=code,
        message=message,
        metadata=RunErrorMeta(tack_kit=RunErrorInfo(retryable=True)),
    )


_LOST: Final = ("turn_lost", "The reply stopped unexpectedly. Please try again.")
_TIMEOUT: Final = ("turn_timeout", "This took too long. Please try again.")


def _start(message_id: str) -> TextMessageStart:
    return TextMessageStart(timestamp=0, message_id=message_id, role="assistant")


def _delta(message_id: str, delta: str) -> TextMessageContent:
    return TextMessageContent(timestamp=0, message_id=message_id, delta=delta)


def _end(message_id: str) -> TextMessageEnd:
    return TextMessageEnd(timestamp=0, message_id=message_id)


def _user(message_id: str, text: str) -> list[ChatEvent]:
    return [
        TextMessageStart(timestamp=0, message_id=message_id, role="user"),
        _delta(message_id, text),
        _end(message_id),
    ]


def _text(
    conv: str,
    turn: str,
    client_turn_id: str,
    message_id: str,
    text: str,
    *,
    seconds: int = _SECONDS,
) -> list[ChatEvent]:
    # Accepted while no run is open (§5.2).
    info = TextSource(client_turn_id=client_turn_id, max_seconds=seconds)
    return [_started(conv, turn, info), *_user(message_id, text)]


def _intent(
    client_turn_id: str,
    intent: str,
    label: str | None = None,
    *,
    seconds: int = _SECONDS,
) -> IntentSource:
    return IntentSource(
        client_turn_id=client_turn_id, intent=intent, label=label, max_seconds=seconds
    )


def _queued(turn: str, info: RunInfo, text: str | None = None) -> Custom:
    value = TurnQueuedValue(turn_id=turn, info=info, text=text)
    return Custom(timestamp=0, name=TURN_QUEUED, value=value.model_dump(mode="json"))


def _dequeued(turn: str, reason: Literal["cancelled", "archived"]) -> Custom:
    value = TurnDequeuedValue(turn_id=turn, reason=reason)
    return Custom(timestamp=0, name=TURN_DEQUEUED, value=value.model_dump(mode="json"))


def _sent_now(turn: str) -> Custom:
    return Custom(
        timestamp=0,
        name=TURN_SENT_NOW,
        value=TurnSentNowValue(turn_id=turn).model_dump(mode="json"),
    )


def _steered(turn: str, message_id: str) -> Custom:
    value = TurnDequeuedValue(turn_id=turn, reason="steered", message_id=message_id)
    return Custom(timestamp=0, name=TURN_DEQUEUED, value=value.model_dump(mode="json"))


def _archived() -> Custom:
    value = ConversationArchivedValue().model_dump(mode="json")
    return Custom(timestamp=0, name=CONVERSATION_ARCHIVED, value=value)


def _card(card_id: str, content: CardContent) -> ActivitySnapshot:
    return ActivitySnapshot(
        timestamp=0, message_id=card_id, activity_type="confirm", content=content
    )


def _save_open() -> OpenCard:
    return OpenCard(actions=_SAVE, data=_SAVE_DATA)


def _save_answered() -> AnsweredCard:
    return AnsweredCard(
        actions=_SAVE, data=_SAVE_DATA, action="yes", summary="Save summary."
    )


def _conversation(
    conv: str,
    scope: str,
    *,
    last_seq: int,
    created_at: int,
    last_active_at: int,
    archived: bool = False,
    open_run_seq: int | None = None,
) -> dict[str, Json]:
    body: dict[str, Json] = {"id": conv, "scope": scope, "archived": archived}
    body["lastSeq"] = last_seq
    if open_run_seq is not None:
        body["openRunSeq"] = open_run_seq
    body["createdAt"] = created_at
    body["lastActiveAt"] = last_active_at
    return body


def _accepted(turn: str, status: str, *, created: bool) -> dict[str, Json]:
    return {"turnId": turn, "status": status, "created": created}


def _cancel_result(turn: str, status: str) -> dict[str, Json]:
    return {"turnId": turn, "status": status}


def _page(
    records: Sequence[dict[str, Json]], *, more: bool, last_seq: int, archived: bool
) -> dict[str, Json]:
    return {
        "events": list(records),
        "hasMore": more,
        "lastSeq": last_seq,
        "archived": archived,
    }


def _tail(
    start: int,
    records: Sequence[dict[str, Json]],
    *,
    more: bool,
    last_seq: int,
) -> dict[str, Json]:
    return {
        "from": start,
        **_page(records, more=more, last_seq=last_seq, archived=False),
    }


def _list(*conversations: dict[str, Json]) -> dict[str, Json]:
    return {"conversations": list(conversations)}


def _health(**lowered: int) -> dict[str, Json]:
    return {"status": "ok", "contract": _V, "limits": {**_LIMITS, **lowered}}


def _frames(records: Sequence[dict[str, Json]]) -> str:
    # The SSE frames of §8.3.
    def data(record: dict[str, Json]) -> str:
        return json.dumps(record["event"], separators=(",", ":"), ensure_ascii=False)

    return "".join(
        f"id: {record['seq']}\ndata: {data(record)}\n\n" for record in records
    )


def _headers(
    token: str | None, contract: str | None, extra: dict[str, Json] | None
) -> dict[str, Json]:
    headers: dict[str, Json] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if contract is not None:
        headers["Tack-Kit-Contract"] = contract
    headers.update(extra or {})
    return headers


def _set_body(request: dict[str, Json], body: Json) -> None:
    if isinstance(body, _Text):
        request["bodyText"] = body.text
    elif isinstance(body, _Base64):
        request["bodyBase64"] = body.data
    elif body is not _NONE:
        request["body"] = body


def _get(
    path: str,
    *,
    token: str | None = _ALICE,
    contract: str | None = _V,
    headers: dict[str, Json] | None = None,
    body: Json = _NONE,
) -> dict[str, Json]:
    request: dict[str, Json] = {
        "method": "GET",
        "path": path,
        "headers": _headers(token, contract, headers),
    }
    _set_body(request, body)
    return request


def _post(
    path: str,
    body: Json = _NONE,
    *,
    token: str | None = _ALICE,
    contract: str | None = _V,
    content_type: str | None = "application/json",
    headers: dict[str, Json] | None = None,
    method: str = "POST",
) -> dict[str, Json]:
    extra: dict[str, Json] = {}
    if content_type is not None:
        extra["Content-Type"] = content_type
    extra.update(headers or {})
    request: dict[str, Json] = {
        "method": method,
        "path": path,
        "headers": _headers(token, contract, extra),
    }
    _set_body(request, body)
    return request


def _ok(
    status: int,
    body: Json = _NONE,
    *,
    headers: dict[str, str] | None = None,
    absent: list[str] | None = None,
    body_text: str | None = None,
) -> dict[str, Json]:
    response: dict[str, Json] = {
        "status": status,
        "headers": {"Tack-Kit-Contract": _V, **(headers or {})},
    }
    if absent is not None:
        response["absentHeaders"] = absent
    if body is not _NONE:
        response["body"] = body
    if body_text is not None:
        response["bodyText"] = body_text
    return response


def _err(
    status: int,
    code: str,
    *,
    headers: dict[str, str] | None = None,
    absent: list[str] | None = None,
) -> dict[str, Json]:
    response = _ok(status, headers=headers, absent=absent)
    response["error"] = code
    return response


class _Builder:
    def __init__(
        self,
        logs: ValidLog,
        description: str,
        rules: list[str],
        *,
        clock: int = _T,
        settings: dict[str, Json] | None = None,
        app: dict[str, Json] | None = None,
    ) -> None:
        self._logs = logs
        self._fixture: dict[str, Json] = {"description": description, "rules": rules}
        if settings is not None:
            self._fixture["settings"] = settings
        if app is not None:
            self._fixture["app"] = app
        self._ids: list[str] = []
        self._start = clock
        self.now = clock
        self._seed: list[Json] = []
        self._steps: list[Json] = []
        self._seq: dict[str, int] = {}
        self._last: dict[str, int] = {}

    def seed(
        self,
        conv: str,
        scope: str,
        created_at: int,
        log: str | Sequence[_Append] | None = None,
        *,
        caller: str = "alice",
        archived: bool = False,
    ) -> list[dict[str, Json]]:
        """Adds a seeded conversation and returns its records."""
        conversation: dict[str, Json] = {
            "id": conv,
            "scope": scope,
            "caller": caller,
            "createdAt": created_at,
        }
        if archived:
            conversation["archived"] = True
        self._seq[conv] = 0
        self._last[conv] = created_at
        if isinstance(log, str):
            records = [
                record.model_dump(mode="json")
                for record in self._logs(log.removeprefix("valid/").split(".")[0])
            ]
            self._seq[conv] = len(records)
            self._last[conv] = records[-1]["event"]["timestamp"]
            self._seed.append({"conversation": conversation, "log": log})
            return records
        records: list[dict[str, Json]] = []
        for timestamp, events in log or []:
            records += self._stamp(conv, timestamp, events)
        self._seed.append({"conversation": conversation, "log": records})
        return records

    def mint(self, *ids: str) -> None:
        """Adds ids to the ids the server mints, in order."""
        self._ids.extend(ids)

    def at(self, clock: int) -> None:
        """Moves the clock forward."""
        assert clock >= self.now, "the clock never goes back"
        self._steps.append({"clock": clock})
        self.now = clock

    def handler(self, mode: Literal["idle", "dead", "finish", "steer"]) -> None:
        """Sets what each handler dispatched from now on does."""
        self._steps.append({"handler": mode})

    def records(
        self, conv: str, *events: ChatEvent, at: int | None = None
    ) -> list[dict[str, Json]]:
        """Numbers one append of a conversation, stamped `at` (default now)."""
        return self._stamp(conv, self.now if at is None else at, list(events))

    def _stamp(
        self, conv: str, timestamp: int, events: Sequence[ChatEvent]
    ) -> list[dict[str, Json]]:
        # A timestamp never goes back (§2.4).
        assert timestamp >= self._last[conv], "a timestamp never decreases"
        self._last[conv] = timestamp
        records: list[dict[str, Json]] = []
        for event in events:
            self._seq[conv] += 1
            stamped = event.model_copy(update={"timestamp": timestamp})
            record = EventRecord(seq=self._seq[conv], event=stamped)
            records.append(record.model_dump(mode="json"))
        return records

    def exchange(
        self,
        request: dict[str, Json],
        response: dict[str, Json],
        *appends: Sequence[dict[str, Json]],
    ) -> None:
        """Adds one exchange with the appends it commits, in order."""
        assert all(appends), "an append holds at least one record"
        self._steps.append(
            {
                "exchange": {
                    "request": request,
                    "response": response,
                    "appended": [list(append) for append in appends],
                }
            }
        )

    def build(self) -> dict[str, Json]:
        """Returns the fixture as JSON data."""
        return {
            **self._fixture,
            "ids": self._ids,
            "clock": self._start,
            "seed": self._seed,
            "steps": self._steps,
        }


HTTP: dict[str, Callable[[ValidLog], dict[str, Json]]] = {}
"""The HTTP fixtures, keyed by name."""


def _http(
    name: str,
) -> Callable[[Callable[[ValidLog], dict[str, Json]]], None]:
    def register(build: Callable[[ValidLog], dict[str, Json]]) -> None:
        HTTP[name] = build

    return register


@_http("health")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "GET /health ignores the request's Tack-Kit-Contract header, however it is "
        "sent, names the default version in its own, and takes no query "
        "parameters.",
        ["§1.5 point 3", "§7.0 header reading", "§7.8"],
    )
    for value in ("9.9.9", "abc", [_V, _V]):
        f.exchange(
            _get(
                "/health",
                token=None,
                contract=None,
                headers={"Tack-Kit-Contract": value},
            ),
            _ok(200, _health()),
        )
    f.exchange(_get("/health?x=1", token=None), _err(422, "invalid_request"))
    return f.build()


@_http("health-unhealthy")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A server whose health probe fails answers GET /health with 503 "
        "unavailable and the error body.",
        ["§7.8", "§9.2"],
        app={"healthy": False},
    )
    f.exchange(_get("/health", token=None), _err(503, "unavailable"))
    return f.build()


@_http("version-negotiation")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A malformed, incompatible or repeated Tack-Kit-Contract header answers "
        "400 contract_unsupported naming the server's default version; a "
        "compatible one, one with spaces around it or none is answered in the "
        "version the server serves, named in the response header. A request "
        "value such as 0.2.7 is not copied.",
        ["§1.5 point 3", "§7.0 header reading"],
    )
    for value in ("0.2", "0.3.0", [_V, _V], "0.2.0, 0.2.0"):
        f.exchange(
            _get("/conversations", headers={"Tack-Kit-Contract": value}),
            _err(400, "contract_unsupported"),
        )
    for value in ("0.2.7", None, _V, " 0.2.0\t"):
        headers = None if value is None else {"Tack-Kit-Contract": value}
        f.exchange(
            _get("/conversations", contract=None, headers=headers),
            _ok(200, _list()),
        )
    return f.build()


_ORIGIN: Final = "https://app.example"
_PREFLIGHT_HEADERS: Final = {
    "Access-Control-Allow-Origin": _ORIGIN,
    "Access-Control-Allow-Methods": "GET, POST",
    "Access-Control-Allow-Headers": (
        "Authorization, Content-Type, Last-Event-ID, Tack-Kit-Contract"
    ),
    "Access-Control-Allow-Credentials": "true",
    "Vary": "Origin",
}


def _options(path: str, origin: str, method: str | None) -> dict[str, Json]:
    headers: dict[str, Json] = {"Origin": origin}
    if method is not None:
        headers["Access-Control-Request-Method"] = method
    return _get(path, token=None, contract=None, headers=headers) | {
        "method": "OPTIONS"
    }


@_http("methods")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A method a known path does not serve, HEAD and OPTIONS included, answers "
        "405 with Allow listing the path's methods; an id that fails its pattern "
        "still makes a known path; a trailing slash makes an unknown path. A "
        "literal segment wins over an id: /conversations/current is never a "
        "conversation named current, and /conversations/current/events names "
        "one that does not exist.",
        ["§2.1", "§2.3", "§7.0 methods and paths", "§9.2"],
    )
    f.seed("c1", "help-panel", _T)
    f.exchange(
        _get("/conversations/c1") | {"method": "HEAD"},
        _ok(405, headers={"Allow": "GET"}),
    )
    f.exchange(
        _get("/conversations") | {"method": "HEAD"},
        _ok(405, headers={"Allow": "GET, POST"}),
    )
    for method, path in (
        ("DELETE", "/conversations/c1"),
        ("DELETE", "/conversations/a.b"),
    ):
        f.exchange(
            _get(path) | {"method": method},
            _err(405, "method_not_allowed", headers={"Allow": "GET"}),
        )
    f.exchange(
        _post("/conversations/c1", {}),
        _err(405, "method_not_allowed", headers={"Allow": "GET"}),
    )
    f.exchange(
        _get("/conversations/c1/"),
        _err(404, "not_found", absent=["Location"]),
    )
    f.exchange(
        _get("/conversations/current") | {"method": "HEAD"},
        _ok(405, headers={"Allow": "GET, POST"}),
    )
    f.exchange(_get("/conversations/current"), _err(422, "invalid_request"))
    f.exchange(
        _get("/conversations/current/events?after=0"),
        _err(404, "conversation_not_found"),
    )
    f.exchange(
        _options("/conversations/c1/turns", _ORIGIN, "POST"),
        _err(
            405,
            "method_not_allowed",
            headers={"Allow": "POST"},
            absent=["Access-Control-Allow-Origin"],
        ),
    )
    return f.build()


@_http("cors")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A preflight from an allowed origin for a method the path serves is "
        "answered 204 before the version check and authentication; any other "
        "OPTIONS answers 405 without Access-Control-Allow-Origin.",
        ["§7.10", "§7.0 methods and paths"],
        settings={"cors": {"origins": [_ORIGIN], "credentials": True}},
    )
    f.seed("c1", "help-panel", _T)
    preflight = _options("/conversations/c1/turns", _ORIGIN, "POST")
    preflight["headers"]["Access-Control-Request-Headers"] = (
        "authorization, content-type, tack-kit-contract"
    )
    f.exchange(preflight, _ok(204, headers=_PREFLIGHT_HEADERS))
    f.exchange(
        _options("/conversations", _ORIGIN, "GET"), _ok(204, headers=_PREFLIGHT_HEADERS)
    )
    refused = ["Access-Control-Allow-Origin"]
    f.exchange(
        _options("/conversations/c1", _ORIGIN, "POST"),
        _err(405, "method_not_allowed", headers={"Allow": "GET"}, absent=refused),
    )
    for origin, method in (("https://other.example", "POST"), (_ORIGIN, None)):
        f.exchange(
            _options("/conversations/c1/turns", origin, method),
            _err(405, "method_not_allowed", headers={"Allow": "POST"}, absent=refused),
        )
    return f.build()


def _nested(levels: int, *, extra: bool = False) -> Json:
    # The innermost container holds a scalar and, with `extra`, an empty array.
    if levels == 1:
        return {"v": 1, "e": []} if extra else {"v": 1}
    inner = _nested(levels - 1, extra=extra)
    return [inner] if levels % 2 == 0 else {"n": inner}


def _note(prefix: str, size: int) -> dict[str, Json]:
    # The compact JSON is 11 bytes plus the note.
    return {"note": prefix + "x" * size}


def _pretty_turn(client_turn_id: str, text: str, page_context: Json) -> _Text:
    body = {"clientTurnId": client_turn_id, "text": text, "pageContext": page_context}
    return _Text(json.dumps(body, indent=2, ensure_ascii=False))


@_http("body-rules")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "Depth counts objects and arrays from 1, empty ones included. A JSON size "
        "is the UTF-8 bytes of the parsed value written compact, characters as "
        "themselves and a line feed as its two-byte escape. The POST media type "
        "is application/json with at most a utf-8 charset, compared "
        "case-insensitively; anything else, a repeated "
        "Content-Type or an empty body answers 415, and a body that is not one "
        "UTF-8 JSON value answers 422. A GET ignores its body.",
        ["§2.5", "§7.0 POST bodies", "§9.2"],
    )
    f.seed("c1", "help-panel", _T)
    f.seed("c2", "help-panel", _T)
    f.handler("idle")
    turns = "/conversations/c1/turns"
    f.mint("t1", "u1")
    deep = {"clientTurnId": "k1", "text": "Depth 32.", "pageContext": _nested(31)}
    f.exchange(
        _post(turns, deep),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "Depth 32.")),
    )
    deeper = {
        "clientTurnId": "k2",
        "text": "Depth 33.",
        "pageContext": _nested(31, extra=True),
    }
    f.exchange(_post(turns, deeper), _err(422, "invalid_request"))
    sized = [
        ("k3", "", 16373, 202, "t2"),
        ("k4", "", 16374, 422, None),
        ("k5", _E_ACUTE + _GRIN, 16367, 202, "t3"),
        ("k6", _E_ACUTE + _GRIN, 16368, 422, None),
    ]
    for client_turn_id, prefix, size, status, turn in sized:
        text = f"Size {client_turn_id}."
        request = _post(turns, _pretty_turn(client_turn_id, text, _note(prefix, size)))
        if turn is None:
            f.exchange(request, _err(status, "invalid_request"))
            continue
        f.mint(turn)
        f.exchange(
            request,
            _ok(status, _accepted(turn, "queued", created=True)),
            f.records(
                "c1",
                _queued(
                    turn,
                    TextSource(max_seconds=_SECONDS, client_turn_id=client_turn_id),
                    text,
                ),
            ),
        )
    spelled = (
        '{"clientTurnId":"k7","text":"Spelled.","pageContext":{"note":"'
        + _BS
        + "u00e9"
        + _BS
        + "/"
        + "x" * 16370
        + '"}}'
    )
    f.mint("t4")
    f.exchange(
        _post(turns, _Text(spelled)),
        _ok(202, _accepted("t4", "queued", created=True)),
        f.records(
            "c1",
            _queued(
                "t4", TextSource(max_seconds=_SECONDS, client_turn_id="k7"), "Spelled."
            ),
        ),
    )
    # A line feed counts as its two-byte escape.
    f.mint("t5")
    newline = _pretty_turn("k8", "Newline.", _note("\n", 16371))
    f.exchange(
        _post(turns, newline),
        _ok(202, _accepted("t5", "queued", created=True)),
        f.records(
            "c1",
            _queued(
                "t5", TextSource(max_seconds=_SECONDS, client_turn_id="k8"), "Newline."
            ),
        ),
    )
    newline = _pretty_turn("k9", "Newline.", _note("\n", 16372))
    f.exchange(_post(turns, newline), _err(422, "invalid_request"))

    turns = "/conversations/c2/turns"
    accepted = [
        ("k1", "APPLICATION/JSON; Charset=UTF-8", "t6", "running"),
        ("k2", 'application/json;charset="utf-8"', "t7", "queued"),
    ]
    for client_turn_id, content_type, turn, status in accepted:
        text = f"Media type {client_turn_id}."
        body = {"clientTurnId": client_turn_id, "text": text}
        if status == "running":
            f.mint(turn, "u2")
            appended = f.records("c2", *_text("c2", turn, client_turn_id, "u2", text))
        else:
            f.mint(turn)
            info = TextSource(max_seconds=_SECONDS, client_turn_id=client_turn_id)
            appended = f.records("c2", _queued(turn, info, text))
        f.exchange(
            _post(turns, body, content_type=content_type),
            _ok(202, _accepted(turn, status, created=True)),
            appended,
        )
    valid = {"clientTurnId": "k3", "text": "Refused."}
    for content_type in (
        "application/json; charset=latin-1",
        "application/json; charset=utf-8; v=1",
        'application/json; charset="utf-8',
        'application/json; "charset"=utf-8',
        "application/json; charset = utf-8",
        "application/problem+json",
        "text/plain",
        None,
        ["application/json", "application/json"],
    ):
        f.exchange(
            _post(turns, valid, content_type=content_type),  # type: ignore[arg-type]
            _err(415, "unsupported_media_type"),
        )
    f.exchange(_post(turns, _Text("")), _err(415, "unsupported_media_type"))
    # RFC 9110 allows an empty parameter, so the broken body decides.
    f.exchange(
        _post(turns, _Text("{"), content_type="application/json;"),
        _err(422, "invalid_request"),
    )
    turn = b'{"clientTurnId":"k3","text":"BOM."}'
    bom = base64.b64encode(b"\xef\xbb\xbf" + turn).decode()
    invalid_utf8 = base64.b64encode(turn.replace(b"BOM.", b"\xff")).decode()
    for body in (
        _Text("  "),
        _Text("{"),
        _Base64(bom),
        _Base64(invalid_utf8),
        _Text('{"clientTurnId":"k3","text":"' + _BS + 'ud800"}'),
    ):
        f.exchange(_post(turns, body), _err(422, "invalid_request"))
    f.exchange(
        _post("/conversations/c2/archive", {"a": 1}), _err(422, "invalid_request")
    )
    f.exchange(
        _get(
            "/conversations/c2",
            headers={"Content-Type": "text/plain"},
            body=_Text("x"),
        ),
        _ok(
            200,
            _conversation(
                "c2",
                "help-panel",
                last_seq=5,
                open_run_seq=1,
                created_at=_T,
                last_active_at=_T,
            ),
        ),
    )
    return f.build()


@_http("query-rules")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A query string is form-urlencoded: empty parts are skipped, names and "
        "values are percent-decoded before they are checked, a repeated name "
        "counts after decoding, and an empty, NUL or non-UTF-8 value answers 422, "
        "never 500. A parameter a route does not take is unknown, and a token in "
        "the query is refused.",
        ["§7.0 parameters", "§2.6"],
        clock=_T + 1000,
    )
    records = f.seed("c1", "page:42", _T, "valid/text-turn.records.jsonl")
    current = _conversation(
        "c1", "page:42", last_seq=10, created_at=_T, last_active_at=_T + 100
    )
    f.exchange(_get("/conversations/current?scope=page%3A42"), _ok(200, current))
    f.exchange(
        _get("/conversations/c1/events?after=%31&limit=2"),
        _ok(200, _page(records[1:3], more=True, last_seq=10, archived=False)),
    )
    f.exchange(
        _get("/conversations/c1/events?&after=8&"),
        _ok(200, _page(records[8:], more=False, last_seq=10, archived=False)),
    )
    for path in (
        "/conversations/c1/events?after=",
        "/conversations?scope=",
        "/conversations/c1/events?after=1&after=1",
        "/conversations/c1/events?after=1&%61fter=2",
        "/conversations?cursor=%00",
        "/conversations?cursor=%FF",
        "/conversations/c1?access_token=t",
    ):
        f.exchange(_get(path), _err(422, "invalid_request"))
    f.exchange(
        _post("/conversations/current?scope=help-panel", {"scope": "help-panel"}),
        _err(422, "invalid_request"),
    )
    f.exchange(
        _get("/conversations/current?scope=help-panel"),
        _err(404, "conversation_not_found"),
    )
    return f.build()


@_http("errors-precedence")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A request that breaks several rules answers the first in the order of "
        "checks, as far as the fixture exercises it: route, version header, "
        "authentication, path ids, query, body media type, size and content, "
        "scope, conversation, then the route's own checks. Readiness, between "
        "the version header and authentication, is not exercised.",
        ["§7.0 order of checks", "§7.4"],
        app={"deniedScopes": ["admin"]},
        clock=_T + 1000,
    )
    f.seed(
        "c1", "help-panel", _T, "valid/archive-while-idle.records.jsonl", archived=True
    )
    f.seed("c2", "help-panel", _T)
    f.exchange(_get("/nope", token=None, contract="x"), _err(404, "not_found"))
    f.exchange(
        _get("/conversations/c2", token=None, contract="x") | {"method": "DELETE"},
        _err(405, "method_not_allowed", headers={"Allow": "GET"}),
    )
    f.exchange(
        _get("/conversations/c2/events?x=1", token=None, contract="x"),
        _err(400, "contract_unsupported"),
    )
    f.exchange(
        _get("/conversations/a.b/events?x=1", token=None), _err(401, "unauthorized")
    )
    f.exchange(
        _get("/conversations/a.b/events?x=1"), _err(404, "conversation_not_found")
    )
    f.exchange(
        _post("/conversations/c2/turns?x=1", _Text("plain"), content_type="text/plain"),
        _err(422, "invalid_request"),
    )
    large = "x" * 70000
    f.exchange(
        _post("/conversations/c2/turns", _Text(large), content_type="text/plain"),
        _err(415, "unsupported_media_type"),
    )
    f.exchange(
        _post("/conversations/c2/turns", _Text("{" + large)),
        _err(413, "body_too_large"),
    )
    f.exchange(
        _post("/conversations/zz9/turns", {"text": "Hi"}),
        _err(422, "invalid_request"),
    )
    f.exchange(_get("/conversations/current?scope=admin"), _err(404, "scope_not_found"))
    answer = {"clientTurnId": "k9", "action": "yes"}
    f.exchange(
        _post("/conversations/zz9/cards/card9/answer", answer),
        _err(404, "conversation_not_found"),
    )
    f.exchange(
        _post("/conversations/c1/cards/a.b/answer", answer), _err(404, "card_not_found")
    )
    f.exchange(
        _post("/conversations/c1/cards/card9/answer", answer),
        _err(409, "conversation_archived"),
    )
    return f.build()


@_http("conversations")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "One clock reading stamps each append, clamped to the previous timestamp, "
        "or to createdAt on an empty log. lastActiveAt is the timestamp of the "
        "latest acceptance append; a replay, assistant output and the start of a "
        "queued turn leave it.",
        ["§2.4", "§7.1"],
    )
    f.seed("c1", "help-panel", _T + 50)
    earlier = [
        (_T + 100, _text("c2", "t1", "k1", "u1", "Hello.")),
        (_T + 900, [_finished("c2", "t1")]),
    ]
    f.seed("c2", "help-panel", _T, earlier)
    f.handler("idle")

    def show(last_seq: int, active: int, open_run: int | None = 1) -> None:
        f.exchange(
            _get("/conversations/c1"),
            _ok(
                200,
                _conversation(
                    "c1",
                    "help-panel",
                    last_seq=last_seq,
                    open_run_seq=open_run,
                    created_at=_T + 50,
                    last_active_at=active,
                ),
            ),
        )

    show(0, _T + 50, None)
    f.mint("t1", "u1")
    first = {"clientTurnId": "k1", "text": "First question."}
    f.exchange(
        _post("/conversations/c1/turns", first),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "First question."), at=_T + 50),
    )
    show(4, _T + 50)
    f.at(_T + 200)
    f.mint("t2")
    second = {"clientTurnId": "k2", "text": "Second question."}
    f.exchange(
        _post("/conversations/c1/turns", second),
        _ok(202, _accepted("t2", "queued", created=True)),
        f.records(
            "c1",
            _queued(
                "t2",
                TextSource(max_seconds=_SECONDS, client_turn_id="k2"),
                "Second question.",
            ),
        ),
    )
    show(5, _T + 200)
    f.at(_T + 300)
    f.exchange(
        _post("/conversations/c1/turns", first),
        _ok(200, _accepted("t1", "running", created=False)),
    )
    show(5, _T + 200)
    f.at(_T + 400)
    f.exchange(
        _post("/conversations/c1/turns/t1/cancel", {}),
        _ok(200, _cancel_result("t1", "cancelled")),
        f.records("c1", _finished("c1", "t1", "cancelled")),
    )
    # The queue is paused (§5.1 rule 6), so no run is open.
    show(6, _T + 200, None)
    f.mint("t2b", "u2b")
    f.exchange(
        _post("/conversations/c2/turns", {"clientTurnId": "k2", "text": "Again."}),
        _ok(202, _accepted("t2b", "running", created=True)),
        f.records("c2", *_text("c2", "t2b", "k2", "u2b", "Again."), at=_T + 900),
    )
    f.exchange(
        _get("/conversations/c2"),
        _ok(
            200,
            _conversation(
                "c2",
                "help-panel",
                last_seq=9,
                open_run_seq=6,
                created_at=_T,
                last_active_at=_T + 900,
            ),
        ),
    )
    return f.build()


@_http("conversation-list")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "Current and the list order by lastActiveAt, then by id compared byte by "
        "byte, never by creation order: aa, created first, is ahead of Zz. Only "
        "seeded ids tie, since a replay knows minted ids only by their order. "
        "Without scope the list leaves out a denied scope; a caller sees only "
        "their own conversations.",
        ["§7.2", "§2.9 rule 2"],
        app={"deniedScopes": ["admin"]},
    )
    for conv, scope in (("b1", "s1"), ("Zz", "s2"), ("ad", "admin")):
        f.seed(conv, scope, _T)
    early = [
        (_T, _text("aa", "t1", "k1", "u1", "Hello.")),
        (_T, [_finished("aa", "t1")]),
    ]
    f.seed("aa", "s2", _T - 100, early)
    f.seed("bb", "s1", _T, caller="bob")

    def body(conv: str, scope: str, at: int = _T) -> dict[str, Json]:
        return _conversation(conv, scope, last_seq=0, created_at=at, last_active_at=at)

    aa = _conversation("aa", "s2", last_seq=5, created_at=_T - 100, last_active_at=_T)
    f.exchange(_get("/conversations/current?scope=s1"), _ok(200, body("b1", "s1")))
    f.exchange(_get("/conversations/current?scope=s2"), _ok(200, aa))
    f.exchange(_get("/conversations?scope=s2"), _ok(200, _list(aa, body("Zz", "s2"))))
    f.at(_T + 10)
    f.mint("a1")
    a1 = body("a1", "s1", _T + 10)
    f.exchange(_post("/conversations", {"scope": "s1"}), _ok(201, a1))
    f.exchange(_get("/conversations/current?scope=s1"), _ok(200, a1))
    for conv, at in (("q9", _T + 20), ("q1", _T + 30)):
        f.at(at)
        f.mint(conv)
        f.exchange(
            _post("/conversations", {"scope": "s3"}), _ok(201, body(conv, "s3", at))
        )
    f.exchange(
        _get("/conversations?scope=s3"),
        _ok(200, _list(body("q1", "s3", _T + 30), body("q9", "s3", _T + 20))),
    )
    f.exchange(_get("/conversations?cursor=x"), _err(422, "invalid_request"))
    everything = _list(
        body("q1", "s3", _T + 30),
        body("q9", "s3", _T + 20),
        a1,
        body("b1", "s1"),
        aa,
        body("Zz", "s2"),
    )
    f.exchange(_get("/conversations"), _ok(200, everything))
    f.exchange(_get("/conversations?scope=admin"), _err(404, "scope_not_found"))
    f.exchange(_get("/conversations", token=_BOB), _ok(200, _list(body("bb", "s1"))))
    f.exchange(_get("/conversations?scope=s2", token=_BOB), _ok(200, _list()))
    return f.build()


@_http("limits")
def _(logs: ValidLog) -> dict[str, Json]:
    lowered = {"eventsPageMax": 2, "conversationsPageMax": 1, "textMaxChars": 10}
    lowered["jsonMaxBytes"] = 16
    f = _Builder(
        logs,
        "Lowered limits are published and enforced: the events route defaults to "
        "a lowered eventsPageMax, and text and JSON sizes are refused one past a "
        "lowered limit and accepted at it.",
        ["§2.7", "§2.5", "§7.8"],
        settings={"limits": lowered},
        clock=_T + 1000,
    )
    records = f.seed("c1", "help-panel", _T, "valid/text-turn.records.jsonl")
    f.seed("c2", "help-panel", _T)
    f.handler("idle")
    f.exchange(_get("/health", token=None), _ok(200, _health(**lowered)))
    for path in (
        "/conversations/c1/events?after=0",
        "/conversations/c1/events?after=0&limit=5",
    ):
        f.exchange(
            _get(path),
            _ok(200, _page(records[:2], more=True, last_seq=10, archived=False)),
        )
    turns = "/conversations/c2/turns"
    ten = "Hi " + _GRIN + " there"
    f.mint("t1", "u1")
    f.exchange(
        _post(turns, {"clientTurnId": "k1", "text": ten}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c2", *_text("c2", "t1", "k1", "u1", ten)),
    )
    f.exchange(
        _post(turns, {"clientTurnId": "k2", "text": ten + "!"}),
        _err(422, "invalid_request"),
    )
    f.mint("t2")
    f.exchange(
        _post(
            turns,
            {"clientTurnId": "k3", "text": "Fine.", "pageContext": {"k": "abcdefgh"}},
        ),
        _ok(202, _accepted("t2", "queued", created=True)),
        f.records(
            "c2",
            _queued(
                "t2", TextSource(max_seconds=_SECONDS, client_turn_id="k3"), "Fine."
            ),
        ),
    )
    f.exchange(
        _post(
            turns,
            {"clientTurnId": "k4", "text": "Fine.", "pageContext": {"k": "abcdefghi"}},
        ),
        _err(422, "invalid_request"),
    )
    return f.build()


@_http("create-window")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "conversationsCreatePerMinute counts a caller's conversations created in "
        "the last 60 000 ms, across scopes, sliding with createdAt. Only a request "
        "that would create is refused, refusals do not count, and Retry-After is "
        "the seconds, rounded up, until a create would succeed.",
        ["§2.7", "§7.2", "§7.9"],
        settings={"limits": {"conversationsCreatePerMinute": 2}},
    )

    def made(conv: str, scope: str, at: int) -> dict[str, Json]:
        return _conversation(conv, scope, last_seq=0, created_at=at, last_active_at=at)

    def refused(seconds: str) -> dict[str, Json]:
        return _err(429, "rate_limited", headers={"Retry-After": seconds})

    f.mint("c1")
    f.exchange(
        _post("/conversations/current", {"scope": "s1"}), _ok(201, made("c1", "s1", _T))
    )
    f.at(_T + 40_000)
    f.mint("c2")
    f.exchange(
        _post("/conversations", {"scope": "s2"}),
        _ok(201, made("c2", "s2", _T + 40_000)),
    )
    f.exchange(_post("/conversations", {"scope": "s1"}), refused("20"))
    f.exchange(
        _post("/conversations/current", {"scope": "s1"}), _ok(200, made("c1", "s1", _T))
    )
    f.exchange(_post("/conversations/current", {"scope": "s3"}), refused("20"))
    f.mint("c3")
    f.exchange(
        _post("/conversations", {"scope": "s1"}, token=_BOB),
        _ok(201, made("c3", "s1", _T + 40_000)),
    )
    f.at(_T + 59_999)
    f.exchange(_post("/conversations", {"scope": "s1"}), refused("1"))
    f.at(_T + 60_000)
    f.mint("c4")
    f.exchange(
        _post("/conversations", {"scope": "s1"}),
        _ok(201, made("c4", "s1", _T + 60_000)),
    )
    f.exchange(_post("/conversations", {"scope": "s1"}), refused("40"))
    return f.build()


def _card_turn_seed(conv: str) -> Sequence[_Append]:
    # A finished run t0 that left card1 open.
    return [
        (_T + 100, _text(conv, "t0", "k0", "u0", "Summarize this page.")),
        (_T + 200, [_card("card1", _save_open())]),
        (_T + 300, [_finished(conv, "t0")]),
    ]


@_http("queue-full")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "queuedTurnsMax counts the user turns waiting behind the open run, queued "
        "intents and card answers included: at 5, five wait and a sixth is "
        "refused with nothing written. A replay is not refused.",
        ["§2.7", "§9.2"],
        app={
            "intents": [
                {"name": "summarize_page", "scopes": "*", "needsCapability": False}
            ],
            "cardKinds": [_SAVE_KIND],
        },
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T, _card_turn_seed("c1"))
    f.handler("idle")
    turns = "/conversations/c1/turns"
    f.mint("t1", "u1")
    f.exchange(
        _post(turns, {"clientTurnId": "k1", "text": "Go."}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "Go.")),
    )
    for n in (2, 3, 4, 5, 6):
        turn = f"t{n}"
        f.mint(turn)
        client_turn_id = f"k{n}"
        if n == 3:
            info: RunInfo = _intent(client_turn_id, "summarize_page")
            request = _post(
                "/conversations/c1/intents",
                {"clientTurnId": client_turn_id, "intent": "summarize_page"},
            )
            events: list[ChatEvent] = [_queued(turn, info)]
        elif n == 6:
            info = CardSource(
                max_seconds=_SECONDS,
                client_turn_id=client_turn_id,
                card_id="card1",
                action="yes",
            )
            request = _post(
                "/conversations/c1/cards/card1/answer",
                {"clientTurnId": client_turn_id, "action": "yes"},
            )
            events = [_queued(turn, info), _card("card1", _save_answered())]
        else:
            text = f"Also {n}."
            info = TextSource(max_seconds=_SECONDS, client_turn_id=client_turn_id)
            request = _post(turns, {"clientTurnId": client_turn_id, "text": text})
            events = [_queued(turn, info, text)]
        f.exchange(
            request,
            _ok(202, _accepted(turn, "queued", created=True)),
            f.records("c1", *events),
        )
    f.exchange(
        _post(turns, {"clientTurnId": "k7", "text": "One more."}),
        _err(429, "turn_queue_full"),
    )
    f.exchange(
        _post(turns, {"clientTurnId": "k2", "text": "Also 2."}),
        _ok(200, _accepted("t2", "queued", created=False)),
    )
    return f.build()


_SUMMARIZE_CAPABILITY: Final[dict[str, Json]] = {
    "id": "summarize",
    "label": "Summarize this page",
    "intent": "summarize_page",
}


@_http("intents")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "An intent is visible when a capability listed for the caller and the "
        "conversation's scope names it, or when the app accepts it without a "
        "capability in that scope; any other answers 422 intent_unknown with "
        "nothing written. The label comes only from a capability.",
        ["§2.9 rule 5", "§4.1", "§7.7", "§9.2"],
        app={
            "intents": [
                {"name": "summarize_page", "scopes": "*", "needsCapability": True},
                {"name": "ping", "scopes": "*", "needsCapability": False},
                {"name": "admin_report", "scopes": ["admin"], "needsCapability": False},
            ],
            "capabilities": {"help-panel": {"alice": [_SUMMARIZE_CAPABILITY]}},
        },
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T)
    f.seed("c2", "help-panel", _T, caller="bob")
    f.seed("c3", "admin", _T)
    f.handler("finish")
    f.exchange(
        _get("/capabilities?scope=help-panel"),
        _ok(200, {"capabilities": [_SUMMARIZE_CAPABILITY]}),
    )
    f.exchange(
        _get("/capabilities?scope=help-panel", token=_BOB),
        _ok(200, {"capabilities": []}),
    )
    cases = [
        ("c1", _ALICE, "k1", "summarize_page", "Summarize this page", "t1"),
        ("c1", _ALICE, "k2", "ping", None, "t2"),
        ("c1", _ALICE, "k3", "admin_report", None, None),
        ("c2", _BOB, "k1", "summarize_page", None, None),
        ("c2", _BOB, "k1", "ping", None, "t3"),
        ("c3", _ALICE, "k1", "admin_report", None, "t4"),
        ("c1", _ALICE, "k4", "never_registered", None, None),
    ]
    for conv, token, client_turn_id, intent, label, turn in cases:
        request = _post(
            f"/conversations/{conv}/intents",
            {"clientTurnId": client_turn_id, "intent": intent},
            token=token,
        )
        if turn is None:
            f.exchange(request, _err(422, "intent_unknown"))
            continue
        f.at(f.now + 100)
        f.mint(turn)
        f.exchange(
            request,
            _ok(202, _accepted(turn, "running", created=True)),
            f.records(
                conv, _started(conv, turn, _intent(client_turn_id, intent, label))
            ),
            f.records(conv, _finished(conv, turn)),
        )
    return f.build()


@_http("intent-labels")
def _(logs: ValidLog) -> dict[str, Json]:
    brief = {"lang": "en", "short": True}
    capabilities = [
        {
            "id": "brief",
            "label": "Summarize briefly",
            "intent": "summarize_page",
            "args": brief,
        },
        {"id": "full", "label": "Summarize", "intent": "summarize_page"},
        {
            "id": "brief_copy",
            "label": "Summarize copy",
            "intent": "summarize_page",
            "args": brief,
        },
    ]
    f = _Builder(
        logs,
        "The label is resolved at acceptance: the first listed capability whose "
        "intent and canonical args match, an absent args counting as {}; else "
        "the first with the intent; else none. A queued turn's turn_queued info "
        "equals its later RunInfo, also when a cancel paused it and the next "
        "turn started it.",
        ["§4.1", "§7.4 comparison", "§5.1 rule 6"],
        app={
            "intents": [
                {"name": "summarize_page", "scopes": "*", "needsCapability": True},
                {"name": "refresh_context", "scopes": "*", "needsCapability": False},
            ],
            "capabilities": {"help-panel": {"alice": capabilities}},
        },
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T)
    f.handler("finish")
    intents = "/conversations/c1/intents"
    cases: list[tuple[str, str, Json, str | None]] = [
        ("k1", "summarize_page", {"short": True, "lang": "en"}, "Summarize briefly"),
        ("k2", "summarize_page", {}, "Summarize"),
        ("k3", "summarize_page", _NONE, "Summarize"),
        ("k4", "summarize_page", {"short": 1}, "Summarize briefly"),
        ("k5", "refresh_context", _NONE, None),
    ]
    for n, (client_turn_id, intent, args, label) in enumerate(cases, start=1):
        body: dict[str, Json] = {"clientTurnId": client_turn_id, "intent": intent}
        if args is not _NONE:
            body["args"] = args
        turn = f"t{n}"
        f.at(f.now + 100)
        f.mint(turn)
        f.exchange(
            _post(intents, body),
            _ok(202, _accepted(turn, "running", created=True)),
            f.records(
                "c1", _started("c1", turn, _intent(client_turn_id, intent, label))
            ),
            f.records("c1", _finished("c1", turn)),
        )
    f.at(f.now + 100)
    f.handler("idle")
    f.mint("t6")
    running = _intent("k6", "summarize_page", "Summarize")
    f.exchange(
        _post(intents, {"clientTurnId": "k6", "intent": "summarize_page"}),
        _ok(202, _accepted("t6", "running", created=True)),
        f.records("c1", _started("c1", "t6", running)),
    )
    f.mint("t7")
    queued = _intent("k7", "summarize_page", "Summarize briefly")
    f.exchange(
        _post(
            intents, {"clientTurnId": "k7", "intent": "summarize_page", "args": brief}
        ),
        _ok(202, _accepted("t7", "queued", created=True)),
        f.records("c1", _queued("t7", queued)),
    )
    f.at(f.now + 100)
    f.exchange(
        _post("/conversations/c1/turns/t6/cancel", {}),
        _ok(200, _cancel_result("t6", "cancelled")),
        f.records("c1", _finished("c1", "t6", "cancelled")),
    )
    f.at(f.now + 100)
    f.handler("finish")
    f.mint("t8")
    last = _intent("k8", "refresh_context")
    f.exchange(
        _post(intents, {"clientTurnId": "k8", "intent": "refresh_context"}),
        _ok(202, _accepted("t8", "queued", created=True)),
        f.records("c1", _started("c1", "t7", queued), _queued("t8", last)),
        f.records("c1", _finished("c1", "t7"), _started("c1", "t8", last)),
        f.records("c1", _finished("c1", "t8")),
    )
    return f.build()


@_http("cancel-matrix")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "Cancel checks an ended turn first, whatever its source, then refuses a "
        "queued card answer or a running server run with turn_not_cancellable, "
        "then dequeues a "
        "queued text or intent turn, then ends a running turn itself before it "
        "answers, so the response reads cancelled. The queued card answer then "
        "waits in a paused queue.",
        ["§5.4 rule 12", "§7.5", "§9.2"],
        app={"cardKinds": [_SAVE_KIND]},
        clock=_T + 60_000,
    )
    f.seed(
        "c1", "help-panel", _T, "valid/archive-while-busy.records.jsonl", archived=True
    )
    f.seed("c2", "help-panel", _T, _card_turn_seed("c2"))
    idle_archive = [
        (_T + 100, _text("c3", "t1", "k1", "u1", "Hello!")),
        (_T + 200, [_finished("c3", "t1")]),
        (
            _T + 300,
            [
                _started("c3", "s1", ServerSource(max_seconds=_SECONDS)),
                _archived(),
                _finished("c3", "s1"),
            ],
        ),
    ]
    f.seed("c3", "help-panel", _T, idle_archive, archived=True)
    server_running = [
        (_T + 100, _text("c4", "t1", "k1", "u1", "Any news?")),
        (
            _T + 200,
            [
                _finished("c4", "t1"),
                _started("c4", "s1", ServerSource(max_seconds=_SECONDS)),
            ],
        ),
    ]
    f.seed("c4", "help-panel", _T, server_running)
    f.handler("idle")

    def cancel(conv: str, turn: str) -> dict[str, Json]:
        return _post(f"/conversations/{conv}/turns/{turn}/cancel", {})

    f.exchange(cancel("c1", "t4"), _ok(200, _cancel_result("t4", "cancelled")))
    f.exchange(cancel("c3", "s1"), _ok(200, _cancel_result("s1", "succeeded")))
    f.exchange(
        cancel("c4", "s1"),
        _err(409, "turn_not_cancellable"),
        f.records("c4", _error(*_LOST)),
    )
    turns = "/conversations/c2/turns"
    f.mint("t1", "u1")
    f.exchange(
        _post(turns, {"clientTurnId": "k1", "text": "Go."}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c2", *_text("c2", "t1", "k1", "u1", "Go.")),
    )
    f.mint("t2")
    f.exchange(
        _post(turns, {"clientTurnId": "k2", "text": "Then this."}),
        _ok(202, _accepted("t2", "queued", created=True)),
        f.records(
            "c2",
            _queued(
                "t2",
                TextSource(max_seconds=_SECONDS, client_turn_id="k2"),
                "Then this.",
            ),
        ),
    )
    f.mint("t3")
    answer = CardSource(
        max_seconds=_SECONDS, client_turn_id="k3", card_id="card1", action="yes"
    )
    f.exchange(
        _post(
            "/conversations/c2/cards/card1/answer",
            {"clientTurnId": "k3", "action": "yes"},
        ),
        _ok(202, _accepted("t3", "queued", created=True)),
        f.records("c2", _queued("t3", answer), _card("card1", _save_answered())),
    )
    f.at(f.now + 100)
    f.exchange(
        cancel("c2", "t2"),
        _ok(200, _cancel_result("t2", "cancelled")),
        f.records("c2", _dequeued("t2", "cancelled")),
    )
    f.exchange(cancel("c2", "t3"), _err(409, "turn_not_cancellable"))
    f.at(f.now + 100)
    f.exchange(
        cancel("c2", "t1"),
        _ok(200, _cancel_result("t1", "cancelled")),
        f.records("c2", _finished("c2", "t1", "cancelled")),
    )
    f.exchange(cancel("c2", "t3"), _err(409, "turn_not_cancellable"))
    f.exchange(cancel("c2", "t1"), _ok(200, _cancel_result("t1", "cancelled")))
    f.exchange(cancel("c2", "t99"), _err(404, "turn_not_found"))
    return f.build()


@_http("send-now")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "Send now sends every queued user turn from the head of the queue "
        "through the named one, together; the user turns keep their order. A queued "
        "intent, or a text turn behind one, is refused with 409 "
        "turn_not_sendable and nothing is written. While the running turn's "
        "handler does not steer, one append records the send now, ends that "
        "turn as cancelled, starts the first sent turn and joins the other to "
        "its run, so the sent turn reads running. A repeated request writes "
        "nothing. A steering handler is asked instead and takes the sent turns "
        "in an append of its own after the request's, so the turn reads queued. "
        "A running, steered or ended turn reads its status and nothing is "
        "written. A cancel of the sent turns' run pauses the queue, and the "
        "next turn accepted starts its first user turn.",
        ["§5.1 rule 6", "§5.2", "§5.4 rule 12", "§7.5", "§9.2"],
        app={"intents": [{"name": "go", "scopes": "*", "needsCapability": False}]},
        clock=_T + 1_000,
    )
    f.seed("c1", "help-panel", _T)
    f.handler("idle")
    turns = "/conversations/c1/turns"

    def submit(key: str, text: str) -> dict[str, Json]:
        return _post(turns, {"clientTurnId": key, "text": text})

    def send_now(turn: str) -> dict[str, Json]:
        return _post(f"/conversations/c1/turns/{turn}/send-now", {})

    def queue(turn: str, key: str, text: str) -> None:
        f.at(f.now + 100)
        f.mint(turn)
        f.exchange(
            submit(key, text),
            _ok(202, _accepted(turn, "queued", created=True)),
            f.records(
                "c1",
                _queued(
                    turn, TextSource(max_seconds=_SECONDS, client_turn_id=key), text
                ),
            ),
        )

    f.mint("t1", "u1")
    f.exchange(
        submit("k1", "List the invoices."),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "List the invoices.")),
    )
    queue("t2", "k2", "Only March.")
    queue("t3", "k3", "And the total.")
    f.at(f.now + 100)
    f.mint("t4")
    f.exchange(
        _post("/conversations/c1/intents", {"clientTurnId": "k4", "intent": "go"}),
        _ok(202, _accepted("t4", "queued", created=True)),
        f.records("c1", _queued("t4", _intent("k4", "go"))),
    )
    queue("t5", "k5", "In euros.")
    f.exchange(send_now("t5"), _err(409, "turn_not_sendable"))
    f.exchange(send_now("t4"), _err(409, "turn_not_sendable"))
    f.at(f.now + 100)
    f.mint("u2", "u3")
    f.exchange(
        send_now("t3"),
        _ok(200, _cancel_result("t3", "running")),
        f.records(
            "c1",
            _sent_now("t3"),
            _finished("c1", "t1", "cancelled"),
            *_text("c1", "t2", "k2", "u2", "Only March."),
            _steered("t3", "u3"),
            *_user("u3", "And the total."),
        ),
    )
    # The response was lost, so the client asks again.
    f.exchange(send_now("t3"), _ok(200, _cancel_result("t3", "running")))
    f.exchange(send_now("t2"), _ok(200, _cancel_result("t2", "running")))
    f.handler("steer")
    f.at(f.now + 100)
    f.exchange(
        _post("/conversations/c1/turns/t2/cancel", {}),
        _ok(200, _cancel_result("t2", "cancelled")),
        f.records("c1", _finished("c1", "t2", "cancelled")),
    )
    f.at(f.now + 100)
    f.mint("t6")
    f.exchange(
        submit("k6", "Rounded."),
        _ok(202, _accepted("t6", "queued", created=True)),
        f.records(
            "c1",
            _started("c1", "t4", _intent("k4", "go")),
            _queued(
                "t6", TextSource(max_seconds=_SECONDS, client_turn_id="k6"), "Rounded."
            ),
        ),
    )
    f.at(f.now + 100)
    f.mint("u5", "u6")
    f.exchange(
        send_now("t6"),
        _ok(200, _cancel_result("t6", "queued")),
        f.records("c1", _sent_now("t6")),
        f.records(
            "c1",
            _steered("t5", "u5"),
            *_user("u5", "In euros."),
            _steered("t6", "u6"),
            *_user("u6", "Rounded."),
        ),
    )
    f.exchange(send_now("t6"), _ok(200, _cancel_result("t6", "running")))
    # Cancelled with the run it joined (§5.4 rule 12).
    f.at(f.now + 100)
    f.exchange(
        _post("/conversations/c1/turns/t5/cancel", {}),
        _ok(200, _cancel_result("t5", "cancelled")),
        f.records("c1", _finished("c1", "t4", "cancelled")),
    )
    f.exchange(send_now("t6"), _ok(200, _cancel_result("t6", "cancelled")))
    f.exchange(send_now("t1"), _ok(200, _cancel_result("t1", "cancelled")))
    f.exchange(send_now("t99"), _err(404, "turn_not_found"))
    return f.build()


def _open_run(conv: str, *queued: Sequence[ChatEvent]) -> Sequence[_Append]:
    # Turn t1 is running with message a1 open.
    appends = [
        (_T + 100, _text(conv, "t1", "k1", "u1", "Summarize the release notes.")),
        (_T + 200, [_start("a1")]),
        (_T + 300, [_delta("a1", "The release ")]),
    ]
    return appends + [(_T + 400 + 100 * n, events) for n, events in enumerate(queued)]


@_http("due-run")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A cancel or an archive that arrives while recovery would end the open "
        "run is decided on the log first: a cancelled or archived open run gets "
        "no RUN_ERROR, a cancelled queued turn is dequeued before recovery's "
        "records, and a refused cancel leaves recovery to write as usual, as do "
        "a cancel of an unknown turn and a cancel of an ended turn, which "
        "returns that turn's final status. A new turn comes after recovery: it "
        "starts at once when the queue was empty, and five queued turns behind "
        "a due run leave room for a sixth. The current and list routes touch no "
        "conversation, so they write no recovery and show the open run, until "
        "a read of the conversation writes it.",
        ["§5.3 rule 11", "§5.4 rules 12 and 13", "§7.2", "§7.4", "§7.5"],
        app={"cardKinds": [_SAVE_KIND]},
        clock=_T + 60_000,
    )
    text2 = TextSource(max_seconds=_SECONDS, client_turn_id="k2")
    refresh = _intent("k3", "refresh_context")
    f.seed("c1", "help-panel", _T, _open_run("c1"))
    f.seed(
        "c2",
        "help-panel",
        _T,
        _open_run(
            "c2", [_queued("t2", text2, "Skip the fixes.")], [_queued("t3", refresh)]
        ),
    )
    f.seed(
        "c3",
        "help-panel",
        _T,
        _open_run("c3", [_queued("t2", text2, "Skip the fixes.")]),
    )
    answer = CardSource(
        max_seconds=_SECONDS, client_turn_id="k2", card_id="card1", action="yes"
    )
    card_seed = [
        (
            _T + 10,
            [
                _started(
                    "c4", "t0", TextSource(max_seconds=_SECONDS, client_turn_id="k0")
                ),
                *_user("u0", "Hi."),
            ],
        ),
        (_T + 20, [_card("card1", _save_open())]),
        (_T + 30, [_finished("c4", "t0")]),
        *_open_run("c4", [_queued("t2", answer), _card("card1", _save_answered())]),
    ]
    f.seed("c4", "help-panel", _T, card_seed)
    f.seed("c5", "help-panel", _T, _open_run("c5"))
    waiting = [f"t{n}" for n in range(2, 7)]
    full = [
        [_queued(turn, _intent(f"k{turn[1]}", "refresh_context"))] for turn in waiting
    ]
    f.seed("c6", "help-panel", _T, _open_run("c6", *full))
    ended = [
        (
            _T + 10,
            [
                _started(
                    "c7", "t0", TextSource(max_seconds=_SECONDS, client_turn_id="k0")
                ),
                *_user("u0", "Hi."),
            ],
        ),
        (_T + 30, [_finished("c7", "t0")]),
        *_open_run("c7"),
    ]
    f.seed("c7", "help-panel", _T, ended)
    f.seed("c8", "help-panel", _T, _open_run("c8"))
    f.seed("c9", "side-panel", _T, _open_run("c9"))
    f.handler("idle")

    def cancel(conv: str, turn: str) -> dict[str, Json]:
        return _post(f"/conversations/{conv}/turns/{turn}/cancel", {})

    f.exchange(
        cancel("c1", "t1"),
        _ok(200, _cancel_result("t1", "cancelled")),
        f.records("c1", _end("a1"), _finished("c1", "t1", "cancelled")),
    )
    f.exchange(
        cancel("c2", "t2"),
        _ok(200, _cancel_result("t2", "cancelled")),
        f.records(
            "c2",
            _dequeued("t2", "cancelled"),
            _end("a1"),
            _error(*_LOST),
            _started("c2", "t3", refresh),
        ),
    )
    archived = _conversation(
        "c3",
        "help-panel",
        last_seq=11,
        archived=True,
        created_at=_T,
        last_active_at=_T + 400,
    )
    f.exchange(
        _post("/conversations/c3/archive", {}),
        _ok(200, archived),
        f.records(
            "c3",
            _dequeued("t2", "archived"),
            _end("a1"),
            _archived(),
            _finished("c3", "t1", "cancelled"),
        ),
    )
    f.exchange(
        cancel("c4", "t2"),
        _err(409, "turn_not_cancellable"),
        f.records("c4", _end("a1"), _error(*_LOST), _started("c4", "t2", answer)),
    )
    f.mint("t9", "u9")
    f.exchange(
        _post("/conversations/c5/turns", {"clientTurnId": "k9", "text": "Retry."}),
        _ok(202, _accepted("t9", "running", created=True)),
        f.records(
            "c5",
            _end("a1"),
            _error(*_LOST),
            *_text("c5", "t9", "k9", "u9", "Retry."),
        ),
    )
    f.mint("t8")
    f.exchange(
        _post("/conversations/c6/turns", {"clientTurnId": "k8", "text": "Sixth."}),
        _ok(202, _accepted("t8", "queued", created=True)),
        f.records(
            "c6",
            _end("a1"),
            _error(*_LOST),
            _started("c6", "t2", _intent("k2", "refresh_context")),
            _queued(
                "t8", TextSource(max_seconds=_SECONDS, client_turn_id="k8"), "Sixth."
            ),
        ),
    )
    f.exchange(
        cancel("c7", "t0"),
        _ok(200, _cancel_result("t0", "succeeded")),
        f.records("c7", _end("a1"), _error(*_LOST)),
    )
    f.exchange(
        cancel("c8", "t99"),
        _err(404, "turn_not_found"),
        f.records("c8", _end("a1"), _error(*_LOST)),
    )
    due = _conversation(
        "c9",
        "side-panel",
        last_seq=6,
        open_run_seq=1,
        created_at=_T,
        last_active_at=_T + 100,
    )
    f.exchange(_get("/conversations/current?scope=side-panel"), _ok(200, due))
    f.exchange(_get("/conversations?scope=side-panel"), _ok(200, _list(due)))
    ended = _conversation(
        "c9", "side-panel", last_seq=8, created_at=_T, last_active_at=_T + 100
    )
    f.exchange(
        _get("/conversations/c9"),
        _ok(200, ended),
        f.records("c9", _end("a1"), _error(*_LOST)),
    )
    return f.build()


@_http("recovery-cause")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "With a 200 ms lease and turns of 1 s (turnDefaultSeconds 1): a lease "
        "expires at its expiry (at or past), a deadline passes only after it, "
        "and recovery names the first cause, so a dead worker gets turn_lost "
        "even long after the deadline, and a live one that never ends gets "
        "turn_timeout, in one append with the queued turn's start. A replay "
        "that arrives while recovery is due writes nothing of its own: recovery"
        " is written first, and the replay reads the status after it.",
        ["§5.3 rule 11", "§2.4", "§7.4", "§9.3"],
        settings={"limits": {"turnDefaultSeconds": 1}, "leaseTtlMs": 200},
    )
    for conv in ("c1", "c2", "c3", "c4"):
        f.seed(conv, "help-panel", _T)

    def events(conv: str, after: int, page: list[dict[str, Json]], last: int):
        return (
            _get(f"/conversations/{conv}/events?after={after}"),
            _ok(200, _page(page, more=False, last_seq=last, archived=False)),
        )

    f.handler("dead")
    f.at(_T + 100)
    f.mint("t1", "u1")
    f.exchange(
        _post("/conversations/c1/turns", {"clientTurnId": "k1", "text": "One."}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "One.", seconds=1)),
    )
    f.at(_T + 299)
    f.exchange(*events("c1", 4, [], 4))
    f.at(_T + 300)
    lost = f.records("c1", _error(*_LOST))
    f.exchange(*events("c1", 4, lost, 5), lost)

    f.at(_T + 400)
    f.mint("t2", "u2")
    f.exchange(
        _post("/conversations/c2/turns", {"clientTurnId": "k1", "text": "Two."}),
        _ok(202, _accepted("t2", "running", created=True)),
        f.records("c2", *_text("c2", "t2", "k1", "u2", "Two.", seconds=1)),
    )
    f.at(_T + 5400)
    lost = f.records("c2", _error(*_LOST))
    f.exchange(*events("c2", 4, lost, 5), lost)

    f.handler("idle")
    f.at(_T + 5500)
    f.mint("t3", "u3")
    f.exchange(
        _post("/conversations/c3/turns", {"clientTurnId": "k1", "text": "Three."}),
        _ok(202, _accepted("t3", "running", created=True)),
        f.records("c3", *_text("c3", "t3", "k1", "u3", "Three.", seconds=1)),
    )
    f.mint("t4")
    f.exchange(
        _post("/conversations/c3/turns", {"clientTurnId": "k2", "text": "Four."}),
        _ok(202, _accepted("t4", "queued", created=True)),
        f.records(
            "c3",
            _queued("t4", TextSource(max_seconds=1, client_turn_id="k2"), "Four."),
        ),
    )
    for step in range(1, 11):
        f.at(_T + 5500 + 100 * step)
    f.exchange(*events("c3", 5, [], 5))
    f.at(_T + 6501)
    f.mint("u4")
    timeout = f.records(
        "c3", _error(*_TIMEOUT), *_text("c3", "t4", "k2", "u4", "Four.", seconds=1)
    )
    f.exchange(*events("c3", 5, timeout, 10), timeout)

    f.handler("dead")
    f.at(_T + 6600)
    five = {"clientTurnId": "k1", "text": "Five."}
    six = {"clientTurnId": "k2", "text": "Six."}
    f.mint("t5", "u5")
    f.exchange(
        _post("/conversations/c4/turns", five),
        _ok(202, _accepted("t5", "running", created=True)),
        f.records("c4", *_text("c4", "t5", "k1", "u5", "Five.", seconds=1)),
    )
    f.mint("t6")
    f.exchange(
        _post("/conversations/c4/turns", six),
        _ok(202, _accepted("t6", "queued", created=True)),
        f.records(
            "c4",
            _queued("t6", TextSource(max_seconds=1, client_turn_id="k2"), "Six."),
        ),
    )
    f.at(_T + 6800)
    f.mint("u6")
    f.exchange(
        _post("/conversations/c4/turns", six),
        _ok(200, _accepted("t6", "running", created=False)),
        f.records(
            "c4", _error(*_LOST), *_text("c4", "t6", "k2", "u6", "Six.", seconds=1)
        ),
    )
    f.exchange(
        _post("/conversations/c4/turns", five),
        _ok(200, _accepted("t5", "failed", created=False)),
    )
    return f.build()


_STREAM_HEADERS: Final = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache, no-transform",
}


@_http("events-and-stream")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A page's lastSeq and archived come from one read and an empty page has "
        "hasMore false. The stream cursor is the larger of after and a trimmed "
        "Last-Event-ID, which only the stream reads. On an archived conversation "
        "the stream sends the records after the cursor with the §8.2 headers, "
        "uncompressed whatever Accept or Accept-Encoding says, and closes after "
        "the last one.",
        ["§7.6", "§8.2", "§8.4", "§8.5", "§7.0 header reading"],
        clock=_T + 1000,
    )
    live = f.seed("c1", "help-panel", _T, "valid/text-turn.records.jsonl")
    f.seed("c2", "help-panel", _T)
    f.mint("s1")
    archive = f.records(
        "c2",
        _started("c2", "s1", ServerSource(max_seconds=_SECONDS)),
        _archived(),
        _finished("c2", "s1"),
    )
    f.exchange(
        _post("/conversations/c2/archive", {}),
        _ok(
            200,
            _conversation(
                "c2",
                "help-panel",
                last_seq=3,
                archived=True,
                created_at=_T,
                last_active_at=_T,
            ),
        ),
        archive,
    )

    def page(conv: str, query: str, body: dict[str, Json], **headers: str) -> None:
        f.exchange(
            _get(
                f"/conversations/{conv}/events?{query}", headers=dict(headers) or None
            ),
            _ok(200, body),
        )

    page(
        "c1", "after=0&limit=4", _page(live[:4], more=True, last_seq=10, archived=False)
    )
    page(
        "c1",
        "after=6&limit=4",
        _page(live[6:], more=False, last_seq=10, archived=False),
    )
    page("c1", "after=10", _page([], more=False, last_seq=10, archived=False))
    whole = _page(live, more=False, last_seq=10, archived=False)
    page("c1", "after=0", whole, **{"Last-Event-ID": "99"})
    page("c1", "after=0", whole, **{"Last-Event-ID": "abc"})
    page(
        "c2",
        "after=1&limit=1",
        _page(archive[1:2], more=True, last_seq=3, archived=True),
    )
    page("c2", "after=3", _page([], more=False, last_seq=3, archived=True))
    f.exchange(_get("/conversations/c1/events?after=99"), _err(409, "cursor_ahead"))
    for after, last_event_id in (("0", "99"), ("99", "3")):
        f.exchange(
            _get(
                f"/conversations/c1/stream?after={after}",
                headers={"Last-Event-ID": last_event_id},
            ),
            _err(409, "cursor_ahead"),
        )
    f.exchange(
        _get("/conversations/c2/stream?after=0", headers={"Last-Event-ID": ["1", "1"]}),
        _err(422, "invalid_request"),
    )
    streams: list[tuple[str, dict[str, Json] | None, list[dict[str, Json]]]] = [
        ("0", None, archive),
        ("1", None, archive[1:]),
        ("3", None, []),
        ("0", {"Last-Event-ID": "3"}, []),
        ("0", {"Last-Event-ID": " 3 "}, []),
        ("3", {"Accept": "application/json"}, []),
        ("1", {"Accept-Encoding": "gzip, br"}, archive[1:]),
    ]
    for after, headers, frames in streams:
        f.exchange(
            _get(f"/conversations/c2/stream?after={after}", headers=headers),
            _ok(
                200,
                headers=_STREAM_HEADERS,
                absent=["Content-Encoding"],
                body_text=_frames(frames),
            ),
        )
    return f.build()


@_http("tail")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "The tail starts at the latest clean start at or before the turns-th last "
        "run start below before, or at 1: a run start with a turn still waiting "
        "behind it is not one. The rest of a page that hit its limit is read from "
        "/events with the same before, and a before past the log reads as the end.",
        ["§7.6", "§7.0 Parameters"],
        clock=_T + 1000,
    )
    # Run starts at 1, 14 and 22. t3 still waits when t2 starts at 14, so only
    # 1 and 22 are clean starts.
    log = f.seed(
        "c1", "help-panel", _T, "valid/queued-two-text-turns-fifo.records.jsonl"
    )
    f.seed("c3", "help-panel", _T)

    def tail(conv: str, query: str, body: dict[str, Json]) -> None:
        path = f"/conversations/{conv}/tail" + (f"?{query}" if query else "")
        f.exchange(_get(path), _ok(200, body))

    def seqs(first: int, end: int) -> list[dict[str, Json]]:
        return log[first - 1 : end - 1]

    tail("c1", "", _tail(1, log, more=False, last_seq=29))
    tail("c1", "turns=1", _tail(22, seqs(22, 30), more=False, last_seq=29))
    tail("c1", "turns=2", _tail(1, log, more=False, last_seq=29))
    tail("c1", "turns=1&before=22", _tail(1, seqs(1, 22), more=False, last_seq=29))
    tail("c1", "turns=1&limit=3", _tail(22, seqs(22, 25), more=True, last_seq=29))
    tail("c1", "turns=1&before=99", _tail(22, seqs(22, 30), more=False, last_seq=29))
    tail("c1", "turns=1&before=1", _tail(1, [], more=False, last_seq=29))
    for query, first, end, more in (
        ("after=24&before=28", 25, 28, False),
        ("after=24&before=28&limit=2", 25, 27, True),
        ("after=27&before=28", 28, 28, False),
        ("after=0&before=3", 1, 3, False),
    ):
        f.exchange(
            _get(f"/conversations/c1/events?{query}"),
            _ok(200, _page(seqs(first, end), more=more, last_seq=29, archived=False)),
        )
    tail("c3", "", _tail(1, [], more=False, last_seq=0))
    for query in (
        "turns=0",
        "turns=abc",
        "before=0",
        "after=1",
        "turns=9007199254740992",
    ):
        f.exchange(
            _get(f"/conversations/c1/tail?{query}"), _err(422, "invalid_request")
        )
    f.exchange(_get("/conversations/c9/tail"), _err(404, "conversation_not_found"))
    return f.build()


@_http("idempotency")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A replay with the same route and meaning fields returns the turn with "
        "created false and writes nothing; an absent args equals {} both ways; "
        "other args, other text or another route answer 409 idempotency_conflict; "
        "pageContext is not compared. A new turn's status is the one its "
        "acceptance append gave it.",
        ["§7.4", "§7.3"],
        app={"intents": [{"name": "go", "scopes": "*", "needsCapability": False}]},
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T)
    f.seed("c2", "help-panel", _T)
    f.handler("idle")
    intents = "/conversations/c1/intents"
    turns = "/conversations/c1/turns"
    f.mint("t1")
    f.exchange(
        _post(intents, {"clientTurnId": "k1", "intent": "go"}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", _started("c1", "t1", _intent("k1", "go"))),
    )
    f.exchange(
        _post(intents, {"clientTurnId": "k1", "intent": "go", "args": {}}),
        _ok(200, _accepted("t1", "running", created=False)),
    )
    f.exchange(
        _post(intents, {"clientTurnId": "k1", "intent": "go", "args": {"a": 1}}),
        _err(409, "idempotency_conflict"),
    )
    f.mint("t2")
    f.exchange(
        _post(intents, {"clientTurnId": "k3", "intent": "go", "args": {}}),
        _ok(202, _accepted("t2", "queued", created=True)),
        f.records("c1", _queued("t2", _intent("k3", "go"))),
    )
    f.exchange(
        _post(intents, {"clientTurnId": "k3", "intent": "go"}),
        _ok(200, _accepted("t2", "queued", created=False)),
    )
    f.mint("t3")
    f.exchange(
        _post(turns, {"clientTurnId": "k2", "text": "Hi"}),
        _ok(202, _accepted("t3", "queued", created=True)),
        f.records(
            "c1",
            _queued("t3", TextSource(max_seconds=_SECONDS, client_turn_id="k2"), "Hi"),
        ),
    )
    f.exchange(
        _post(turns, {"clientTurnId": "k2", "text": "Hi "}),
        _err(409, "idempotency_conflict"),
    )
    f.exchange(
        _post(intents, {"clientTurnId": "k2", "intent": "go"}),
        _err(409, "idempotency_conflict"),
    )
    f.exchange(
        _post(turns, {"clientTurnId": "k2", "text": "Hi", "pageContext": {"p": 1}}),
        _ok(200, _accepted("t3", "queued", created=False)),
    )
    f.handler("finish")
    f.at(f.now + 100)
    f.mint("t4", "u4")
    hello = {"clientTurnId": "k1", "text": "Hello"}
    f.exchange(
        _post("/conversations/c2/turns", hello),
        _ok(202, _accepted("t4", "running", created=True)),
        f.records("c2", *_text("c2", "t4", "k1", "u4", "Hello")),
        f.records("c2", _finished("c2", "t4")),
    )
    f.exchange(
        _post("/conversations/c2/turns", hello),
        _ok(200, _accepted("t4", "succeeded", created=False)),
    )
    return f.build()


def render_http(build: Callable[[ValidLog], dict[str, Json]], logs: ValidLog) -> str:
    """Render one HTTP fixture exactly as it is committed."""
    fixture = HttpFixture.model_validate_json(json.dumps(build(logs)))
    data = fixture.model_dump(mode="json", exclude_unset=True)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def describe_http(logs: ValidLog) -> list[tuple[str, str]]:
    """List each HTTP fixture with its description, for the fixtures README."""
    return [(name, build(logs)["description"]) for name, build in HTTP.items()]


def _say(client_turn_id: str, seconds: int = _SECONDS) -> TextSource:
    return TextSource(client_turn_id=client_turn_id, max_seconds=seconds)


@_http("turn-duration-off")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "With the default settings a request may not name a duration: a body "
        "with maxSeconds, on any of the three turn routes, answers 422 "
        "invalid_request and writes nothing, and /health has no "
        "turnRequestMaxSeconds. A turn runs with "
        "turnDefaultSeconds, or with the duration the app gives its intent, and "
        "its RUN_STARTED carries it.",
        ["§2.7", "§4.1", "§7.3", "§7.8"],
        app={
            "intents": [
                {"name": "ping", "scopes": "*", "needsCapability": False},
                {
                    "name": "deep_search",
                    "scopes": "*",
                    "needsCapability": False,
                    "maxSeconds": 3600,
                },
            ],
            "cardKinds": [_SAVE_KIND],
        },
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T)
    f.seed("c2", "help-panel", _T, _card_turn_seed("c2"))
    f.handler("finish")
    f.exchange(_get("/health", token=None), _ok(200, _health()))
    turns = "/conversations/c1/turns"
    intents = "/conversations/c1/intents"
    for body in (
        {"clientTurnId": "k1", "text": "Hi", "maxSeconds": 60},
        {"clientTurnId": "k1", "intent": "ping", "maxSeconds": 600},
    ):
        path = turns if "text" in body else intents
        f.exchange(_post(path, body), _err(422, "invalid_request"))
    f.exchange(
        _post(
            "/conversations/c2/cards/card1/answer",
            {"clientTurnId": "k1", "action": "yes", "maxSeconds": 60},
        ),
        _err(422, "invalid_request"),
    )
    f.at(f.now + 100)
    f.mint("t1", "u1")
    f.exchange(
        _post(turns, {"clientTurnId": "k1", "text": "Hi"}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "Hi")),
        f.records("c1", _finished("c1", "t1")),
    )
    for client_turn_id, intent, seconds, turn in (
        ("k2", "ping", _SECONDS, "t2"),
        ("k3", "deep_search", 3600, "t3"),
    ):
        f.at(f.now + 100)
        f.mint(turn)
        f.exchange(
            _post(intents, {"clientTurnId": client_turn_id, "intent": intent}),
            _ok(202, _accepted(turn, "running", created=True)),
            f.records(
                "c1",
                _started("c1", turn, _intent(client_turn_id, intent, seconds=seconds)),
            ),
            f.records("c1", _finished("c1", turn)),
        )
    return f.build()


@_http("turn-duration-lowered")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "A server that lowers only turnMaxSeconds, to 300, lowers the default "
        "duration with it: /health publishes turnDefaultSeconds 300, and a "
        "turn whose request and app name no duration runs with 300.",
        ["§2.7"],
        settings={"limits": {"turnMaxSeconds": 300}},
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T)
    f.exchange(
        _get("/health", token=None),
        _ok(200, _health(turnMaxSeconds=300, turnDefaultSeconds=300)),
    )
    f.handler("finish")
    f.mint("t1", "u1")
    f.exchange(
        _post("/conversations/c1/turns", {"clientTurnId": "k1", "text": "Hi"}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "Hi", seconds=300)),
        f.records("c1", _finished("c1", "t1")),
    )
    return f.build()


@_http("turn-duration")
def _(logs: ValidLog) -> dict[str, Json]:
    f = _Builder(
        logs,
        "With turnMaxSeconds 86400, turnDefaultSeconds 300 and "
        "turnRequestMaxSeconds 900, /health publishes all three and a request "
        "on any turn route may name a duration from 1 to 900; 0 or 901 answers "
        "422 invalid_request and writes nothing. The app may shorten a named "
        "duration, never lengthen it. A queued turn's turn_queued carries the "
        "duration it will run with, and the archive run of an idle conversation "
        "has turnDefaultSeconds. maxSeconds is a meaning field, compared as "
        "the request named it: a replay that names the same duration is a "
        "replay even when the app shortened it, and one that names another "
        "duration, the one the turn ran with included, or names one where the "
        "first named none or the reverse, answers 409 idempotency_conflict.",
        ["§2.7", "§4.1", "§5.4 rule 13", "§7.3", "§7.4", "§7.8"],
        settings={
            "limits": {
                "turnMaxSeconds": 86_400,
                "turnDefaultSeconds": 300,
                "turnRequestMaxSeconds": 900,
            }
        },
        app={
            "intents": [
                {
                    "name": "quick_check",
                    "scopes": "*",
                    "needsCapability": False,
                    "maxSeconds": 120,
                },
            ],
            "cardKinds": [_SAVE_KIND],
        },
        clock=_T + 1000,
    )
    f.seed("c1", "help-panel", _T)
    f.seed("c2", "help-panel", _T)
    f.seed("c3", "help-panel", _T, _card_turn_seed("c3"))
    f.seed("c4", "help-panel", _T)
    f.exchange(
        _get("/health", token=None),
        _ok(
            200,
            _health(
                turnMaxSeconds=86_400,
                turnDefaultSeconds=300,
                turnRequestMaxSeconds=900,
            ),
        ),
    )
    f.handler("finish")
    turns = "/conversations/c1/turns"
    intents = "/conversations/c1/intents"
    answer_path = "/conversations/c3/cards/card1/answer"
    for seconds in (0, 901):
        for path, body in (
            (turns, {"clientTurnId": "k1", "text": "Hi"}),
            (intents, {"clientTurnId": "k1", "intent": "quick_check"}),
            (answer_path, {"clientTurnId": "k1", "action": "yes"}),
        ):
            f.exchange(
                _post(path, {**body, "maxSeconds": seconds}),
                _err(422, "invalid_request"),
            )
    f.at(f.now + 100)
    f.mint("t1", "u1")
    f.exchange(
        _post(turns, {"clientTurnId": "k1", "text": "Hi", "maxSeconds": 900}),
        _ok(202, _accepted("t1", "running", created=True)),
        f.records("c1", *_text("c1", "t1", "k1", "u1", "Hi", seconds=900)),
        f.records("c1", _finished("c1", "t1")),
    )
    for client_turn_id, asked, seconds, turn in (
        ("k2", 300, 120, "t2"),
        ("k3", 1, 1, "t3"),
    ):
        f.at(f.now + 100)
        f.mint(turn)
        body = {"clientTurnId": client_turn_id, "intent": "quick_check"}
        f.exchange(
            _post(intents, {**body, "maxSeconds": asked}),
            _ok(202, _accepted(turn, "running", created=True)),
            f.records(
                "c1",
                _started(
                    "c1",
                    turn,
                    _intent(client_turn_id, "quick_check", seconds=seconds),
                ),
            ),
            f.records("c1", _finished("c1", turn)),
        )
    replay = {"clientTurnId": "k2", "intent": "quick_check", "maxSeconds": 300}
    f.exchange(
        _post(intents, replay),
        _ok(200, _accepted("t2", "succeeded", created=False)),
    )
    f.exchange(
        _post(intents, {**replay, "maxSeconds": 120}),
        _err(409, "idempotency_conflict"),
    )
    f.at(f.now + 100)
    f.mint("t4")
    answer = CardSource(
        max_seconds=45, client_turn_id="k1", card_id="card1", action="yes"
    )
    f.exchange(
        _post(answer_path, {"clientTurnId": "k1", "action": "yes", "maxSeconds": 45}),
        _ok(202, _accepted("t4", "running", created=True)),
        f.records("c3", _started("c3", "t4", answer), _card("card1", _save_answered())),
        f.records("c3", _finished("c3", "t4")),
    )
    f.at(f.now + 100)
    f.mint("s1")
    f.exchange(
        _post("/conversations/c4/archive", {}),
        _ok(
            200,
            _conversation(
                "c4",
                "help-panel",
                last_seq=3,
                archived=True,
                created_at=_T,
                last_active_at=_T,
            ),
        ),
        f.records(
            "c4",
            _started("c4", "s1", ServerSource(max_seconds=300)),
            _archived(),
            _finished("c4", "s1"),
        ),
    )
    f.handler("idle")
    turns = "/conversations/c2/turns"
    f.at(f.now + 100)
    f.mint("t5", "u5")
    f.exchange(
        _post(turns, {"clientTurnId": "k1", "text": "First."}),
        _ok(202, _accepted("t5", "running", created=True)),
        f.records("c2", *_text("c2", "t5", "k1", "u5", "First.", seconds=300)),
    )
    f.at(f.now + 100)
    f.mint("t6")
    queued = {"clientTurnId": "k2", "text": "Second.", "maxSeconds": 30}
    f.exchange(
        _post(turns, queued),
        _ok(202, _accepted("t6", "queued", created=True)),
        f.records("c2", _queued("t6", _say("k2", 30), "Second.")),
    )
    f.exchange(_post(turns, queued), _ok(200, _accepted("t6", "queued", created=False)))
    for other in (
        {**queued, "maxSeconds": 31},
        {"clientTurnId": "k2", "text": "Second."},
    ):
        f.exchange(_post(turns, other), _err(409, "idempotency_conflict"))
    for seconds in (300, 600):
        f.exchange(
            _post(
                turns, {"clientTurnId": "k1", "text": "First.", "maxSeconds": seconds}
            ),
            _err(409, "idempotency_conflict"),
        )
    return f.build()
