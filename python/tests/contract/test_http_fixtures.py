"""Checks every HTTP fixture on its own; test_http_server.py replays them."""

import base64
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl

import pytest
from contract_schema import CONTRACT_DIR, schema_validator
from pydantic import BaseModel, TypeAdapter, ValidationError
from test_fixtures import AG_UI_EVENT, CONTRACT_RECORD, check_stream

from tack_kit.contract import (
    AnswerCard,
    CancelResult,
    CapabilityList,
    Conversation,
    ConversationList,
    CreateConversation,
    EmptyBody,
    EventRecord,
    EventsPage,
    Health,
    Limits,
    RunError,
    RunFinished,
    RunStarted,
    SendNowResult,
    SubmitIntent,
    SubmitTurn,
    TailPage,
    TurnAccepted,
)
from tack_kit.contract.custom import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    TurnQueuedValue,
)
from tack_kit.contract.events import Custom
from tack_kit.contract.http_fixtures import (
    ClockStep,
    Exchange,
    ExchangeStep,
    HandlerStep,
    HttpFixture,
    Request,
    Response,
)
from tack_kit.contract.runs import (
    CardSource,
    IntentSource,
    RunInfo,
    ServerSource,
    TextSource,
)
from tack_kit.contract.wire import CONTRACT_VERSION, Id
from tack_kit.log.clean import CleanStarts

FIXTURES_DIR = CONTRACT_DIR / "fixtures"
HTTP_FILES = sorted((FIXTURES_DIR / "http").glob("*.json"))
VERSION = re.compile(
    r"^(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})$"
)

DEFAULT_LIMITS: dict[str, int] = {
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

# CONTRACT.md §2.7.
TURN_SECONDS_MAX = 86_400

# Copied by hand from CONTRACT.md §9.2.
ERROR_STATUS: dict[str, int] = {
    "contract_unsupported": 400,
    "unauthorized": 401,
    "forbidden": 403,
    "not_found": 404,
    "scope_not_found": 404,
    "conversation_not_found": 404,
    "turn_not_found": 404,
    "card_not_found": 404,
    "method_not_allowed": 405,
    "conversation_archived": 409,
    "idempotency_conflict": 409,
    "card_answered": 409,
    "card_expired": 409,
    "turn_not_cancellable": 409,
    "turn_not_sendable": 409,
    "cursor_ahead": 409,
    "body_too_large": 413,
    "unsupported_media_type": 415,
    "invalid_request": 422,
    "card_action_unknown": 422,
    "intent_unknown": 422,
    "invalid_args": 422,
    "turn_queue_full": 429,
    "rate_limited": 429,
    "internal": 500,
    "unavailable": 503,
}

_ID = "[^/]+"


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    request: type[BaseModel] | None
    success: str | None


def _route(
    method: str, path: str, request: type[BaseModel] | None, success: str | None
) -> Route:
    return Route(method, re.compile(f"^{path}$"), request, success)


ROUTES = [
    _route("POST", "/conversations/current", CreateConversation, "Conversation"),
    _route("GET", "/conversations/current", None, "Conversation"),
    _route("POST", "/conversations", CreateConversation, "Conversation"),
    _route("GET", "/conversations", None, "ConversationList"),
    _route("GET", f"/conversations/{_ID}", None, "Conversation"),
    _route("POST", f"/conversations/{_ID}/archive", EmptyBody, "Conversation"),
    _route("POST", f"/conversations/{_ID}/turns", SubmitTurn, "TurnAccepted"),
    _route("POST", f"/conversations/{_ID}/intents", SubmitIntent, "TurnAccepted"),
    _route(
        "POST", f"/conversations/{_ID}/cards/{_ID}/answer", AnswerCard, "TurnAccepted"
    ),
    _route(
        "POST", f"/conversations/{_ID}/turns/{_ID}/cancel", EmptyBody, "CancelResult"
    ),
    _route(
        "POST",
        f"/conversations/{_ID}/turns/{_ID}/send-now",
        EmptyBody,
        "SendNowResult",
    ),
    _route("GET", f"/conversations/{_ID}/events", None, "EventsPage"),
    _route("GET", f"/conversations/{_ID}/tail", None, "TailPage"),
    _route("GET", f"/conversations/{_ID}/stream", None, None),
    _route("GET", "/capabilities", None, "CapabilityList"),
    _route("GET", "/health", None, "Health"),
]

SUCCESS_MODELS: dict[str, type[BaseModel]] = {
    "Conversation": Conversation,
    "ConversationList": ConversationList,
    "TurnAccepted": TurnAccepted,
    "CancelResult": CancelResult,
    "SendNowResult": SendNowResult,
    "EventsPage": EventsPage,
    "TailPage": TailPage,
    "CapabilityList": CapabilityList,
    "Health": Health,
}


def _clean_starts(records: list[Any]) -> list[int]:
    starts = CleanStarts()
    for record in records:
        starts.add(record["seq"], json.dumps(record["event"]).encode())
    return starts.clean


def _by_name(paths: list[Path]) -> list[Any]:
    return [pytest.param(path, id=path.stem) for path in paths]


def _load(path: Path) -> HttpFixture:
    return HttpFixture.model_validate_json(path.read_text(encoding="utf-8"))


def _exchanges(fixture: HttpFixture) -> Iterator[Exchange]:
    for step in fixture.steps:
        if isinstance(step, ExchangeStep):
            yield step.exchange


def _routes_of(path: str) -> list[Route]:
    # CONTRACT.md §7.0.
    path = path.split("?", 1)[0]
    matched = [route for route in ROUTES if route.pattern.match(path)]
    return [route for route in matched if _ID not in route.pattern.pattern] or matched


def _match(request: Request) -> Route | None:
    for route in _routes_of(request.path):
        if route.method == request.method:
            return route
    return None


def _served(path: str) -> set[str]:
    # CONTRACT.md §7.0.
    return {route.method for route in _routes_of(path)}


def _header(headers: dict[str, Any], name: str) -> Any:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _limits(fixture: HttpFixture) -> dict[str, int]:
    lowered = (fixture.settings.limits if fixture.settings else None) or {}
    limits = {**DEFAULT_LIMITS, **lowered}
    if "turnDefaultSeconds" not in lowered:
        # CONTRACT.md §2.7.
        limits["turnDefaultSeconds"] = min(
            DEFAULT_LIMITS["turnDefaultSeconds"], limits["turnMaxSeconds"]
        )
    return limits


def _object(value: Any) -> dict[str, Any] | None:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def _array(value: Any) -> list[Any] | None:
    return cast("list[Any]", value) if isinstance(value, list) else None


_BODY_FIELDS = {"body", "body_text", "body_base64"}


def _has_body(request: Request) -> bool:
    return bool(request.model_fields_set & _BODY_FIELDS)


def _raw(request: Request) -> bytes:
    if request.body_text is not None:
        return request.body_text.encode()
    if request.body_base64 is not None:
        return base64.b64decode(request.body_base64)
    return json.dumps(request.body, ensure_ascii=False).encode()


class _BrokenError(Exception):
    pass


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise _BrokenError("duplicate key")
    return dict(pairs)


def _refuse_constant(name: str) -> Any:
    raise _BrokenError(f"non-finite number {name}")


def _parse(raw: bytes) -> Any:
    # CONTRACT.md §7.0.
    try:
        text = raw.decode("utf-8")
        if text.startswith(chr(0xFEFF)):
            raise _BrokenError("byte order mark")
        return json.loads(
            text, object_pairs_hook=_refuse_duplicates, parse_constant=_refuse_constant
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _BrokenError(str(error)) from error


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    if (members := _object(value)) is not None:
        for key, item in members.items():
            yield key
            yield from _strings(item)
    for item in _array(value) or []:
        yield from _strings(item)


def depth(value: Any) -> int:
    if (members := _object(value)) is not None:
        return 1 + max((depth(item) for item in members.values()), default=0)
    if (items := _array(value)) is not None:
        return 1 + max((depth(item) for item in items), default=0)
    return 0


_SHORT_ESCAPES = {'"': 2, "\\": 2, "\b": 2, "\f": 2, "\n": 2, "\r": 2, "\t": 2}


def _string_size(text: str) -> int:
    size = 2
    for char in text:
        if char in _SHORT_ESCAPES:
            size += 2
        elif ord(char) < 0x20:
            size += 6
        else:
            size += len(char.encode("utf-8"))
    return size


def json_size(value: Any) -> int:
    if isinstance(value, str):
        return _string_size(value)
    if value is True:
        return 4
    if value is False:
        return 5
    if value is None:
        return 4
    if isinstance(value, int):
        return len(str(value))
    if isinstance(value, float):
        # One spelling; fixtures put no fraction on a size limit (§2.5).
        return len(_es_number(value))
    if (members := _object(value)) is not None:
        sizes = [_string_size(k) + 1 + json_size(v) for k, v in members.items()]
        return 2 + sum(sizes) + max(len(sizes) - 1, 0)
    if (items := _array(value)) is not None:
        sizes = [json_size(item) for item in items]
        return 2 + sum(sizes) + max(len(sizes) - 1, 0)
    raise AssertionError(f"no size for {value!r}")


def _breaks(raw: bytes, model: type[BaseModel], limits: dict[str, int]) -> str | None:
    try:
        value = _parse(raw)
    except _BrokenError as error:
        return f"not one UTF-8 JSON value: {error}"
    for text in _strings(value):
        if chr(0) in text:
            return "NUL"
        if any(0xD800 <= ord(char) <= 0xDFFF for char in text):
            return "unpaired surrogate"
    if depth(value) > limits["jsonMaxDepth"]:
        return "depth"
    try:
        model.model_validate_json(json.dumps(value))
    except ValidationError:
        return "model"
    members = _object(value)
    assert members is not None
    for key in ("pageContext", "context", "args"):
        if key in members and json_size(members[key]) > limits["jsonMaxBytes"]:
            return f"{key} size"
    if "text" in members and len(str(members["text"])) > limits["textMaxChars"]:
        return "text length"
    # CONTRACT.md §7.3.
    if "maxSeconds" in members:
        allowed = limits.get("turnRequestMaxSeconds")
        if allowed is None:
            return "maxSeconds while turnRequestMaxSeconds is off"
        if members["maxSeconds"] > allowed:
            return "maxSeconds above turnRequestMaxSeconds"
    return None


_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _parameter_value(value: str) -> str | None:
    # RFC 9110 §5.6.6.
    if _TOKEN.fullmatch(value):
        return value
    if (quoted := _QUOTED.fullmatch(value)) is not None:
        return re.sub(r"\\(.)", r"\1", quoted[1])
    return None


def media_type_is_json(content_type: str) -> bool:
    media_type, *parameters = content_type.split(";")
    if media_type.strip(" \t").lower() != "application/json":
        return False
    for parameter in parameters:
        parameter = parameter.strip(" \t")
        if not parameter:
            continue
        name, equals, value = parameter.partition("=")
        if not equals or not _TOKEN.fullmatch(name) or name.lower() != "charset":
            return False
        charset = _parameter_value(value)
        if charset is None or charset.lower() != "utf-8":
            return False
    return True


def _json_media(request: Request) -> bool:
    # CONTRACT.md §7.0.
    content_type = _header(request.headers, "Content-Type")
    return isinstance(content_type, str) and media_type_is_json(content_type)


def _json_post(request: Request) -> bool:
    return request.method == "POST" and "?" not in request.path and _json_media(request)


@dataclass
class _Log:
    conversation: str
    created_at: int
    records: list[EventRecord] = field(default_factory=list[EventRecord])
    # CONTRACT.md §10.
    append_starts: set[int] = field(default_factory=set[int])


def _seed_logs(fixture: HttpFixture) -> dict[str, _Log]:
    logs: dict[str, _Log] = {}
    for seed in fixture.seed:
        log = _Log(seed.conversation.id, seed.conversation.created_at)
        if isinstance(seed.log, str):
            assert re.fullmatch(r"valid/[a-z0-9-]+\.records\.jsonl", seed.log)
            lines = (FIXTURES_DIR / seed.log).read_text(encoding="utf-8").splitlines()
        else:
            lines = [_compact(record) for record in seed.log]
        log.records = [EventRecord.model_validate_json(line) for line in lines]
        assert [record.seq for record in log.records] == list(
            range(1, len(log.records) + 1)
        ), f"seed {log.conversation} does not count from 1"
        logs[log.conversation] = log
    return logs


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _conversation_of(request: Request) -> str | None:
    found = re.match(r"^/conversations/([^/?]+)", request.path)
    if found is None or found[1] == "current":
        return None
    return found[1]


def _last_active_at(log: _Log) -> int:
    # CONTRACT.md §2.4.
    accepted = {log.created_at}
    queued: set[str] = set()
    for record in log.records:
        event = record.event
        if isinstance(event, Custom) and event.name == TURN_QUEUED:
            assert isinstance(event.value, dict)
            queued.add(str(event.value["turnId"]))
            accepted.add(event.timestamp)
        elif (
            isinstance(event, RunStarted)
            and event.run_id not in queued
            and not isinstance(event.metadata.tack_kit, ServerSource)
        ):
            accepted.add(event.timestamp)
    return max(accepted)


def _replay_logs(fixture: HttpFixture) -> dict[str, _Log]:
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        conversation = _conversation_of(exchange.request)
        created = exchange.response.status == 201 and isinstance(
            exchange.response.body, dict
        )
        if created:
            body = Conversation.model_validate_json(json.dumps(exchange.response.body))
            logs[body.id] = _Log(body.id, body.created_at)
        if not exchange.appended:
            continue
        assert conversation in logs, f"{exchange.request.path} appends to no log"
        log = logs[conversation]
        for append in exchange.appended:
            log.append_starts.add(len(log.records) + 1)
            for record in append:
                parsed = EventRecord.model_validate_json(json.dumps(record))
                assert parsed.model_dump_json() == _compact(record), (
                    "not a compact record"
                )
                assert parsed.seq == len(log.records) + 1, f"seq {parsed.seq} skips"
                log.records.append(parsed)
    return logs


def _records(exchange: Exchange) -> list[dict[str, Any]]:
    # CONTRACT.md §10.
    return [record for append in exchange.appended for record in append]


def _parsed(exchange: Exchange) -> list[EventRecord]:
    return [
        EventRecord.model_validate_json(json.dumps(record))
        for record in _records(exchange)
    ]


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_round_trips_byte_for_byte(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    fixture = HttpFixture.model_validate_json(text)
    data = fixture.model_dump(mode="json", exclude_unset=True)

    assert json.dumps(data, indent=2, ensure_ascii=False) + "\n" == text
    aliases = {info.alias for info in Limits.model_fields.values()}
    assert set(_limits(fixture)) <= aliases
    assert len(fixture.ids) == len(set(fixture.ids)), "an id is minted twice"
    clocks = [fixture.clock] + [
        step.clock for step in fixture.steps if isinstance(step, ClockStep)
    ]
    assert clocks == sorted(clocks), "the clock goes back"


def test_http_fixture_refuses_an_unknown_key() -> None:
    data = json.loads(HTTP_FILES[0].read_text(encoding="utf-8"))
    data["server"] = {}

    with pytest.raises(ValidationError):
        HttpFixture.model_validate_json(json.dumps(data))


def test_http_fixture_request_has_at_most_one_body() -> None:
    # A JSON {"text": ...} and a raw text body must not be confused (§10).
    request: dict[str, Any] = {
        "method": "POST",
        "path": "/conversations",
        "headers": {},
    }

    assert Request.model_validate({**request, "body": {"text": "Hi"}}).body == {
        "text": "Hi"
    }
    with pytest.raises(ValidationError):
        Request.model_validate({**request, "body": {}, "bodyText": "{}"})


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_requests_break_what_they_claim(path: Path) -> None:
    fixture = _load(path)
    limits = _limits(fixture)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        route = _match(request)
        if route is None:
            # Only a route or method check may refuse a request no route takes.
            assert response.status in (204, 404, 405), request.path
            continue
        if route.request is None or not _has_body(request):
            continue
        broken = _breaks(_raw(request), route.request, limits)
        if 200 <= response.status < 300:
            assert broken is None, f"{request.path} is accepted but breaks {broken}"
        elif response.error == "invalid_request" and _json_post(request):
            assert broken is not None, f"{request.path} breaks nothing"


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_responses_match_the_contract(path: Path) -> None:
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        _check_response(request, response)


def _check_response(request: Request, response: Response) -> None:
    version = _header(response.headers, "Tack-Kit-Contract")
    assert isinstance(version, str), "every response carries Tack-Kit-Contract (§1.5)"
    assert VERSION.match(version)
    route = _match(request)
    if response.error is not None:
        assert ERROR_STATUS.get(response.error) == response.status, response.error
        assert "body" not in response.model_fields_set
    elif response.status >= 300:
        # A HEAD response has no body, so no error code.
        assert request.method == "HEAD", f"{request.path}: an error needs its code"
    if response.status == 405:
        # CONTRACT.md §7.0.
        served = _served(request.path)
        allow = ", ".join(method for method in ("GET", "POST") if method in served)
        assert _header(response.headers, "Allow") == allow, request.path
    if "body" in response.model_fields_set:
        assert route is not None, request.path
        assert route.success is not None, request.path
        assert 200 <= response.status < 300
        SUCCESS_MODELS[route.success].model_validate_json(json.dumps(response.body))
        schema_validator(route.success).validate(response.body)
    if response.body_text is not None:
        assert route is not None, request.path
        assert route.success is None, request.path
        assert _stream_frames(response.body_text) == response.body_text
        for frame in _frames(response.body_text):
            assert frame.model_dump_json()


# CONTRACT.md §7.0 steps 1 to 5.
_BEFORE_BODY = {
    "not_found",
    "method_not_allowed",
    "contract_unsupported",
    "unavailable",
    "unauthorized",
    "forbidden",
    "internal",
}


def _answered_before_body(request: Request, response: Response) -> bool:
    if response.status == 204 or response.error in _BEFORE_BODY:
        return True
    if response.error == "invalid_request":
        return "?" in request.path
    segments = request.path.split("?", 1)[0].split("/")
    position = {"conversation_not_found": 2}.get(str(response.error))
    if response.error in _ITEM_NOT_FOUND:
        position = 4
    return position is not None and not _well_formed(segments[position])


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_post_media_types_follow_the_contract(path: Path) -> None:
    # CONTRACT.md §7.0 step 7.
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        if request.method != "POST":
            continue
        refused = (
            not _json_media(request) or not _has_body(request) or not _raw(request)
        )
        if not refused:
            assert response.status != 415, request.path
        elif not _answered_before_body(request, response):
            assert response.error == "unsupported_media_type", request.path


def _version_refused(request: Request) -> bool:
    # CONTRACT.md §1.5 point 3, §7.0, §1.4.
    value = _header(request.headers, "Tack-Kit-Contract")
    if value is None:
        return False
    if not isinstance(value, str) or not VERSION.match(value.strip(" \t")):
        return True
    major, minor, _ = (int(part) for part in value.strip(" \t").split("."))
    served_major, served_minor, _ = (int(part) for part in CONTRACT_VERSION.split("."))
    if served_major == 0:
        return (major, minor) != (served_major, served_minor)
    return major != served_major


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_version_header_decides_contract_unsupported(
    path: Path,
) -> None:
    # CONTRACT.md §1.5.
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        assert _header(response.headers, "Tack-Kit-Contract") == CONTRACT_VERSION
        health = request.path.split("?", 1)[0] == "/health"
        if not _version_refused(request) or health:
            assert response.error != "contract_unsupported", request.path
        elif not _answered_at_route_step(response):
            assert response.error == "contract_unsupported", request.path


def _answered_at_route_step(response: Response) -> bool:
    # CONTRACT.md §7.0 step 1.
    if response.status in (204, 405) or response.error in ("internal", "unavailable"):
        return True
    return response.status == 404 and response.error in (None, "not_found")


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_streams_carry_the_stream_headers(path: Path) -> None:
    # CONTRACT.md §8.2.
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        route = _match(request)
        if route is None or route.request is not None or route.success is not None:
            continue
        if response.status != 200:
            continue
        headers = response.headers
        assert _header(headers, "Content-Type") == "text/event-stream; charset=utf-8"
        assert _header(headers, "Cache-Control") == "no-cache, no-transform"
        absent = {name.lower() for name in response.absent_headers or []}
        assert "content-encoding" in absent, request.path


# Copied by hand from CONTRACT.md §7.10.
PREFLIGHT_METHODS = "GET, POST"
PREFLIGHT_HEADERS = "Authorization, Content-Type, Last-Event-ID, Tack-Kit-Contract"


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_preflights_follow_the_contract(path: Path) -> None:
    # CONTRACT.md §7.10.
    fixture = _load(path)
    cors = fixture.settings.cors if fixture.settings else None
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        if request.method != "OPTIONS":
            continue
        origin = _header(request.headers, "Origin")
        wanted = _header(request.headers, "Access-Control-Request-Method")
        served = _served(request.path)
        if cors is None or origin not in cors.origins or wanted not in served:
            assert response.status == (405 if served else 404), request.path
            absent = {name.lower() for name in response.absent_headers or []}
            assert "access-control-allow-origin" in absent, request.path
            continue
        expected = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": PREFLIGHT_METHODS,
            "Access-Control-Allow-Headers": PREFLIGHT_HEADERS,
            "Vary": "Origin",
            "Tack-Kit-Contract": CONTRACT_VERSION,
        }
        if cors.credentials:
            expected["Access-Control-Allow-Credentials"] = "true"
        assert response.status == 204, request.path
        assert "body" not in response.model_fields_set
        for name, value in expected.items():
            assert _header(response.headers, name) == value, (request.path, name)


_RETRY = re.compile("retry: [0-9]+")


def _stream_frames(text: str) -> str:
    # CONTRACT.md §10, §8.3, §8.5.
    kept: list[str] = []
    for index, block in enumerate(text.split("\n\n")):
        lines = [line for line in block.split("\n") if line and line[0] != ":"]
        if index == 0 and lines and _RETRY.fullmatch(lines[0]):
            lines = lines[1:]
        if lines:
            kept.append("\n".join(lines))
    return "".join(block + "\n\n" for block in kept)


def _frames(text: str) -> Iterator[EventRecord]:
    # CONTRACT.md §8.3.
    text = _stream_frames(text)
    for frame in text.split("\n\n")[:-1]:
        lines = frame.split("\n")
        assert len(lines) == 2, frame
        assert lines[0].startswith("id: "), frame
        assert lines[1].startswith("data: "), frame
        data = lines[1].removeprefix("data: ")
        record = EventRecord.model_validate_json(
            f'{{"seq":{lines[0][4:]},"event":{data}}}'
        )
        assert record.event.model_dump_json() == data, "data is not the compact event"
        yield record


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_logs_follow_the_contract(path: Path) -> None:
    fixture = _load(path)
    logs = _replay_logs(fixture)
    for log in logs.values():
        check_stream(log.records, append_starts=log.append_starts)
        for record in log.records:
            raw = json.loads(record.model_dump_json())
            CONTRACT_RECORD.validate(raw)
            AG_UI_EVENT.validate(raw["event"])
            if isinstance(record.event, RunStarted | RunFinished):
                assert record.event.thread_id == log.conversation
            assert record.event.timestamp >= log.created_at


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_bodies_agree_with_the_log(path: Path) -> None:
    fixture = _load(path)
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        conversation = _conversation_of(exchange.request)
        body = _object(exchange.response.body)
        if exchange.response.status == 201 and body is not None:
            logs[str(body["id"])] = _Log(str(body["id"]), int(body["createdAt"]))
        if conversation in logs:
            logs[conversation].records.extend(_parsed(exchange))
        listed = _array(body.get("conversations")) if body is not None else None
        for item in listed or [body]:
            if (found := _object(item)) is not None and found.get("id") in logs:
                _check_conversation(found, logs[str(found["id"])])
        if conversation is None or conversation not in logs:
            continue
        records = [json.loads(r.model_dump_json()) for r in logs[conversation].records]
        query = dict(parse_qsl(exchange.request.path.partition("?")[2]))
        events = _array(body.get("events")) if body is not None else None
        if body is not None and events is not None:
            # CONTRACT.md §7.6: a page ends below `before`; a tail starts at `from`.
            end = min(int(query.get("before", len(records) + 1)) - 1, len(records))
            start = int(query.get("after", "0"))
            if "from" in body:
                start = int(body["from"]) - 1
                assert start + 1 in (1, *_clean_starts(records))
            assert events == records[start : start + len(events)]
            assert body["lastSeq"] == len(records)
            assert body["hasMore"] == (start + len(events) < end)
        if exchange.response.body_text is not None:
            cursor = max(
                int(query.get("after", "0")),
                int(
                    str(
                        _header(exchange.request.headers, "Last-Event-ID") or "0"
                    ).strip()
                ),
            )
            frames = [
                json.loads(f.model_dump_json())
                for f in _frames(exchange.response.body_text)
            ]
            assert frames == records[cursor:]


def _check_conversation(body: dict[str, Any], log: _Log) -> None:
    open_run: int | None = None
    archived = False
    for record in log.records:
        if isinstance(record.event, RunStarted):
            open_run = record.seq
        elif isinstance(record.event, RunFinished | RunError):
            open_run = None
        elif isinstance(record.event, Custom):
            archived |= record.event.name == CONVERSATION_ARCHIVED
    assert body.get("openRunSeq") == open_run, body["id"]
    assert body["archived"] == archived, body["id"]
    assert body["lastSeq"] == len(log.records)
    assert body["createdAt"] == log.created_at
    assert body["lastActiveAt"] == _last_active_at(log), body["id"]


def _steps(fixture: HttpFixture) -> Iterator[tuple[int, Exchange]]:
    # The clock reading each exchange runs at.
    now = fixture.clock
    for step in fixture.steps:
        if isinstance(step, ClockStep):
            now = step.clock
        elif isinstance(step, ExchangeStep):
            yield now, step.exchange


def _status(records: list[EventRecord], turn: str) -> str | None:
    # CONTRACT.md §5.3.
    status: str | None = None
    open_run: str | None = None
    host = _host(records, turn)
    for record in records:
        event = record.event
        if isinstance(event, RunStarted):
            open_run = event.run_id
            status = "running" if event.run_id == turn else status
        elif isinstance(event, RunFinished | RunError):
            if open_run in (turn, host):
                cancelled = (
                    isinstance(event, RunFinished) and event.outcome.type == "cancelled"
                )
                failed = isinstance(event, RunError)
                status = (
                    "failed" if failed else "cancelled" if cancelled else "succeeded"
                )
            open_run = None
        elif (
            isinstance(event, Custom)
            and (_object(event.value) or {}).get("turnId") == turn
        ):
            if event.name == TURN_QUEUED:
                status = "queued"
            elif event.name == TURN_DEQUEUED:
                steered = _steered_notice(record) is not None
                status = "running" if steered else "cancelled"
    return status


def _steered_notice(record: EventRecord) -> dict[str, Any] | None:
    event = record.event
    value = _object(event.value) if isinstance(event, Custom) else None
    if isinstance(event, Custom) and event.name == TURN_DEQUEUED and value:
        return value if value.get("reason") == "steered" else None
    return None


def _host(records: list[EventRecord], turn: str) -> str | None:
    # CONTRACT.md §5.2.
    open_run: str | None = None
    for record in records:
        notice = _steered_notice(record)
        if isinstance(record.event, RunStarted):
            open_run = record.event.run_id
        elif notice is not None and notice.get("turnId") == turn:
            return open_run
    return None


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_stamps_follow_the_clock(path: Path) -> None:
    # CONTRACT.md §2.4.
    fixture = _load(path)
    logs = _seed_logs(fixture)
    for now, exchange in _steps(fixture):
        body = _object(exchange.response.body)
        if exchange.response.status == 201 and body is not None:
            assert body["createdAt"] == now, exchange.request.path
            logs[str(body["id"])] = _Log(str(body["id"]), now)
        if not exchange.appended:
            continue
        log = logs[str(_conversation_of(exchange.request))]
        previous = log.records[-1].event.timestamp if log.records else log.created_at
        for parsed in _parsed(exchange):
            assert parsed.event.timestamp == max(previous, now), (
                f"{exchange.request.path}: seq {parsed.seq}"
            )
            log.records.append(parsed)


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_turn_statuses_follow_the_log(path: Path) -> None:
    # CONTRACT.md §7.4, §7.5.
    fixture = _load(path)
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        response = exchange.response
        body = _object(response.body)
        if response.status == 201 and body is not None:
            logs[str(body["id"])] = _Log(str(body["id"]), int(body["createdAt"]))
        conversation = _conversation_of(exchange.request)
        before = list(logs[conversation].records) if conversation in logs else []
        appended = _parsed(exchange)
        if conversation in logs:
            logs[conversation].records.extend(appended)
        if response.error == "turn_not_sendable":
            # CONTRACT.md §7.5.
            turn = exchange.request.path.split("?", 1)[0].split("/")[4]
            assert _not_sendable(before, turn), exchange.request.path
            assert _writes_only_recovery(before, appended), exchange.request.path
        if response.error == "turn_not_cancellable":
            # Rules 11 and 12.
            turn = exchange.request.path.split("?", 1)[0].split("/")[4]
            assert _not_cancellable(before, turn), exchange.request.path
        if body is None or "turnId" not in body or response.status >= 300:
            continue
        turn = str(body["turnId"])
        after = before + appended
        if exchange.request.path.endswith("/send-now"):
            _check_send_now(before, appended, turn, body["status"])
        elif "created" not in body:
            assert body["status"] == _status(after, turn), exchange.request.path
            prior = _status(before, turn)
            if prior in _ENDED:
                # CONTRACT.md §5.4 rule 12.
                assert _writes_only_recovery(before, appended), exchange.request.path
            elif prior in ("queued", "running"):
                # Rules 11 and 12, §7.5.
                assert not _not_cancellable(before, turn), exchange.request.path
                assert body["status"] == "cancelled", exchange.request.path
                own = _cancel_index(appended, _host(before, turn) or turn)
                assert own is not None, f"{exchange.request.path}: nothing written"
                assert own <= _first_end(appended), (
                    f"{exchange.request.path}: another run ends first"
                )
        elif body["created"]:
            # CONTRACT.md §5.2.
            assert response.status == 202, exchange.request.path
            first = next(
                n
                for n, record in enumerate(after)
                if turn in _ids_in([json.loads(record.model_dump_json())])
            )
            assert first >= len(before), f"{exchange.request.path}: not new"
            assert body["status"] == _status(after[: first + 1], turn)
        else:
            assert response.status == 200, exchange.request.path
            assert _writes_only_recovery(before, appended), (
                f"{exchange.request.path}: a replay writes"
            )
            assert body["status"] == _status(after, turn), exchange.request.path


def _check_send_now(
    before: list[EventRecord], appended: list[EventRecord], turn: str, status: Any
) -> None:
    # CONTRACT.md §7.5.
    steering = next(
        (
            n
            for n, record in enumerate(appended)
            if _steered_notice(record) is not None
            and not any(isinstance(r.event, RunStarted) for r in appended[:n])
        ),
        len(appended),
    )
    own, handler = appended[:steering], appended[steering:]
    assert status == _status(before + own, turn), turn
    prior, open_run = _status(before, turn), _open_run(before)
    if prior != "queued":
        assert _writes_only_recovery(before, appended), turn
        return
    assert open_run is not None, turn
    queue = _queue(before)
    sent = queue[: queue.index(turn) + 1]
    if turn in _sent(before):
        assert _writes_only_recovery(before, own), turn
    else:
        assert own, turn
        assert _sent_now_turn(own[0]) == turn, turn
        own = own[1:]
    assert not any(_sent_now_turn(record) is not None for record in own), turn
    if handler:
        # CONTRACT.md §5.2.
        assert _writes_only_recovery(before, own), turn
        notices = [_steered_notice(record) for record in handler]
        taken = [str(notice["turnId"]) for notice in notices if notice is not None]
        assert taken[: len(sent)] == sent, turn
    elif _cancel_index(own, open_run) is None:
        assert _writes_only_recovery(before, own), turn
    else:
        assert _source(before, open_run) != "server", turn
        assert _cancel_index(own, open_run) == _first_end(own), turn
        started = [r.event.run_id for r in own if isinstance(r.event, RunStarted)]
        assert started[:1] == sent[:1], turn
        notices = [_steered_notice(record) for record in own]
        joined = [str(notice["turnId"]) for notice in notices if notice is not None]
        assert joined == sent[1:], turn


def _sent_now_turn(record: EventRecord) -> str | None:
    event = record.event
    if isinstance(event, Custom) and event.name == TURN_SENT_NOW:
        return str((_object(event.value) or {}).get("turnId"))
    return None


def _queue(records: list[EventRecord]) -> list[str]:
    # CONTRACT.md §5.1 rule 6.
    queue: list[str] = []
    for record in records:
        event = record.event
        value = _object(event.value) if isinstance(event, Custom) else None
        turn = str((value or {}).get("turnId"))
        if isinstance(event, Custom) and event.name == TURN_QUEUED:
            queue.append(turn)
        elif isinstance(event, Custom) and event.name == TURN_DEQUEUED:
            queue.remove(turn)
        elif isinstance(event, RunStarted) and event.run_id in queue:
            queue.remove(event.run_id)
    return queue


def _sent(records: list[EventRecord]) -> list[str]:
    # CONTRACT.md §7.5.
    sent: list[str] = []
    for n, record in enumerate(records):
        turn = _sent_now_turn(record)
        if turn is not None:
            queue = _queue(records[:n])
            sent = queue[: queue.index(turn) + 1]
    waiting = _queue(records)
    return [turn for turn in sent if turn in waiting]


def _not_sendable(records: list[EventRecord], turn: str) -> bool:
    # CONTRACT.md §7.5.
    queue = _queue(records)
    if turn not in queue:
        return False
    ahead = queue[: queue.index(turn) + 1]
    return any(_source(records, other) != "text" for other in ahead)


# CONTRACT.md §4.1.
_TURN_ROUTES = {"turns": "text", "intents": "intent", "answer": "card"}


def _turn_route(request: Request) -> str | None:
    if request.method != "POST":
        return None
    return _TURN_ROUTES.get(request.path.split("?", 1)[0].rsplit("/", 1)[-1])


def _meaning(request: Request, route: str) -> str:
    # CONTRACT.md §7.4.
    sent = _object(_parse(_raw(request)))
    assert sent is not None
    fields: dict[str, Any] = {}
    if "maxSeconds" in sent:
        fields["maxSeconds"] = sent["maxSeconds"]
    if route == "text":
        return _jcs({**fields, "text": sent["text"]})
    if route == "intent":
        fields["intent"] = sent["intent"]
    else:
        card = request.path.split("?", 1)[0].split("/")[4]
        fields.update(cardId=card, action=sent["action"])
    return _jcs({**fields, "args": sent.get("args", {})})


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_turns_run_with_the_duration_they_get(path: Path) -> None:
    # CONTRACT.md §2.7.
    fixture = _load(path)
    limits = _limits(fixture)
    app = fixture.app.intents if fixture.app and fixture.app.intents else []
    chosen = {intent.name: intent.max_seconds for intent in app}
    longest = limits["turnMaxSeconds"]
    assert all(seconds is None or seconds <= longest for seconds in chosen.values())
    for exchange in _exchanges(fixture):
        events = [record.event for record in _parsed(exchange)]
        for event, after in pairwise([*events, None]):
            if not isinstance(event, RunStarted):
                continue
            info = event.metadata.tack_kit
            assert info.max_seconds <= longest, exchange.request.path
            # CONTRACT.md §2.7.
            archive = isinstance(after, Custom) and after.name == CONVERSATION_ARCHIVED
            if archive:
                assert isinstance(info, ServerSource), exchange.request.path
                assert info.max_seconds == limits["turnDefaultSeconds"]
        route = _turn_route(exchange.request)
        accepted = _object(exchange.response.body)
        if route is None or exchange.response.status != 202 or accepted is None:
            continue
        sent = _object(_parse(_raw(exchange.request)))
        assert sent is not None
        named = sent.get("maxSeconds")
        by_app = chosen.get(sent["intent"]) if route == "intent" else None
        given = [seconds for seconds in (named, by_app) if seconds is not None]
        expected = min(given) if given else limits["turnDefaultSeconds"]
        infos: list[RunInfo] = []
        for record in _parsed(exchange):
            event = record.event
            if isinstance(event, RunStarted) and event.run_id == accepted["turnId"]:
                infos.append(event.metadata.tack_kit)
            elif isinstance(event, Custom) and event.name == TURN_QUEUED:
                value = TurnQueuedValue.model_validate_json(json.dumps(event.value))
                if value.turn_id == accepted["turnId"]:
                    infos.append(value.info)
        # Its RUN_STARTED, when the exchange shows it, repeats its turn_queued info.
        assert infos, f"{exchange.request.path}: {sent}"
        assert {info.max_seconds for info in infos} == {expected}, (
            f"{exchange.request.path}: {sent}"
        )


def _seeded_keys(log: _Log) -> dict[str, tuple[str, str | None]]:
    # A seeded log does not keep the meaning fields, so those are unknown.
    keys: dict[str, tuple[str, str | None]] = {}
    for record in log.records:
        event, info = record.event, None
        if isinstance(event, RunStarted):
            info = event.metadata.tack_kit
        elif isinstance(event, Custom) and event.name == TURN_QUEUED:
            info = TurnQueuedValue.model_validate_json(json.dumps(event.value)).info
        if isinstance(info, TextSource | IntentSource | CardSource):
            keys[info.client_turn_id] = (info.source, None)
    return keys


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_replays_follow_the_key_and_its_meaning(path: Path) -> None:
    # CONTRACT.md §7.4.
    fixture = _load(path)
    limits = _limits(fixture)
    keys = {key: _seeded_keys(log) for key, log in _seed_logs(fixture).items()}
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        body = _object(response.body)
        if response.status == 201 and body is not None:
            keys[str(body["id"])] = {}
        route = _turn_route(request)
        conversation = _conversation_of(request)
        if route is None or conversation not in keys or not _has_body(request):
            continue
        model = _match(request)
        if model is None or model.request is None:
            continue
        if _breaks(_raw(request), model.request, limits) is not None:
            continue
        sent = _object(_parse(_raw(request)))
        assert sent is not None
        known = keys[conversation].get(str(sent["clientTurnId"]))
        meaning = _meaning(request, route)
        same = known is not None and known[0] == route and known[1] in (None, meaning)
        if response.status == 202:
            assert known is None, f"{request.path}: a known key is accepted again"
            keys[conversation][str(sent["clientTurnId"])] = (route, meaning)
        elif response.status == 200:
            assert same, f"{request.path}: a replay of another request"
        elif response.error == "idempotency_conflict":
            assert known is not None, f"{request.path}: the key is new"
            assert not (known[0] == route and known[1] == meaning), (
                f"{request.path}: the same request conflicts"
            )


_ENDED = {"succeeded", "cancelled", "failed"}


def _source(records: list[EventRecord], turn: str) -> str | None:
    for record in records:
        event = record.event
        if isinstance(event, RunStarted) and event.run_id == turn:
            return event.metadata.tack_kit.source
        value = _object(event.value) if isinstance(event, Custom) else None
        if (
            isinstance(event, Custom)
            and event.name == TURN_QUEUED
            and value is not None
            and value.get("turnId") == turn
        ):
            return str((_object(value.get("info")) or {}).get("source"))
    return None


def _not_cancellable(records: list[EventRecord], turn: str) -> bool:
    # CONTRACT.md §5.4 rule 12.
    status = _status(records, turn)
    source = _source(records, _host(records, turn) or turn)
    if status is None or status in _ENDED:
        return False
    return source == "server" or (source == "card" and status == "queued")


def _cancel_index(records: list[EventRecord], turn: str) -> int | None:
    # CONTRACT.md §5.4 rule 12.
    for n, record in enumerate(records):
        event = record.event
        if (
            isinstance(event, RunFinished)
            and event.run_id == turn
            and event.outcome.type == "cancelled"
        ):
            return n
        value = _object(event.value) if isinstance(event, Custom) else None
        if (
            isinstance(event, Custom)
            and event.name == TURN_DEQUEUED
            and value is not None
            and value.get("turnId") == turn
            and value.get("reason") == "cancelled"
        ):
            return n
    return None


def _first_end(records: list[EventRecord]) -> int:
    return next(
        (
            n
            for n, record in enumerate(records)
            if isinstance(record.event, RunFinished | RunError)
        ),
        len(records),
    )


def _writes_only_recovery(
    before: list[EventRecord], appended: list[EventRecord]
) -> bool:
    # CONTRACT.md §5.3 rule 11.
    waiting = _waiting(before)
    open_run = _open_run(before)
    started = False
    for record in appended:
        event = record.event
        if started and _steered_notice(record) is not None:
            # Sent turns join the run that recovery started (§7.5).
            continue
        started = started or isinstance(event, RunStarted)
        if isinstance(event, Custom) and event.name in (
            TURN_QUEUED,
            TURN_DEQUEUED,
            TURN_SENT_NOW,
            CONVERSATION_ARCHIVED,
        ):
            return False
        if isinstance(event, RunStarted) and not (
            event.run_id in waiting or isinstance(event.metadata.tack_kit, ServerSource)
        ):
            return False
        if isinstance(event, RunFinished | RunError) and open_run is not None:
            if not isinstance(event, RunError) or event.code not in _RECOVERY_CODES:
                return False
            open_run = None
    return True


def _open_run(records: list[EventRecord]) -> str | None:
    open_run: str | None = None
    for record in records:
        if isinstance(record.event, RunStarted):
            open_run = record.event.run_id
        elif isinstance(record.event, RunFinished | RunError):
            open_run = None
    return open_run


DEFAULT_LEASE_TTL_MS = 30_000
_RECOVERY_CODES = {"turn_lost", "turn_timeout"}


# CONTRACT.md §7.0 step 9, §5.3 rule 11.
_LOOKED_UP = {
    "conversation_archived",
    "idempotency_conflict",
    "card_answered",
    "card_expired",
    "card_action_unknown",
    "intent_unknown",
    "invalid_args",
    "turn_not_cancellable",
    "turn_not_sendable",
    "turn_queue_full",
    "cursor_ahead",
}

_ITEM_NOT_FOUND = {"turn_not_found", "card_not_found"}

_ID_TYPE: TypeAdapter[str] = TypeAdapter(Id)


def _well_formed(segment: str) -> bool:
    try:
        _ID_TYPE.validate_python(segment)
    except ValidationError:
        return False
    return True


def _deadline(event: RunStarted) -> int:
    # CONTRACT.md §5.3 rule 11.
    return event.timestamp + event.metadata.tack_kit.max_seconds * 1000


def _touches(exchange: Exchange) -> bool:
    response = exchange.response
    if 200 <= response.status < 300 or response.error in _LOOKED_UP:
        return True
    if _conversation_of(exchange.request) is None:
        return False
    if response.error == "rate_limited":
        return True
    if response.error in _ITEM_NOT_FOUND:
        segments = exchange.request.path.split("?", 1)[0].split("/")
        return _well_formed(segments[4])
    return False


def _ends_with_recovery(exchange: Exchange, open_run: str) -> bool:
    # Rule 11.
    ends = [
        record.event
        for record in _parsed(exchange)
        if isinstance(record.event, RunFinished | RunError)
    ]
    if not ends:
        return False
    path = exchange.request.path.split("?", 1)[0]
    segments = path.split("/")
    ends_it_itself = exchange.response.status == 200 and (
        path.endswith("/archive")
        or (path.endswith("/cancel") and segments[4] == open_run)
    )
    first = ends[0]
    if not ends_it_itself:
        return isinstance(first, RunError) and first.code in _RECOVERY_CODES
    return (
        isinstance(first, RunFinished)
        and first.run_id == open_run
        and first.outcome.type == "cancelled"
        and not any(
            isinstance(end, RunError) and end.code in _RECOVERY_CODES for end in ends
        )
    )


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_recovery_names_the_first_cause(path: Path) -> None:
    # CONTRACT.md §5.3 rule 11, §10.
    fixture = _load(path)
    ttl = fixture.settings.lease_ttl_ms if fixture.settings else None
    if ttl is None:
        ttl = DEFAULT_LEASE_TTL_MS
    # By conversation: the open run's id, deadline and lease expiry. None means no
    # handler mode was set before it started.
    open_runs: dict[str, tuple[str, int, float | None]] = {}
    for log in _seed_logs(fixture).values():
        run, deadline, last = None, 0, 0
        for record in log.records:
            last = record.event.timestamp
            if isinstance(record.event, RunStarted):
                run = record.event.run_id
                deadline = _deadline(record.event)
            elif isinstance(record.event, RunFinished | RunError):
                run = None
        if run is not None:
            expiry = last + ttl
            assert expiry <= fixture.clock, f"seeded {run}: lease not expired"
            assert expiry <= deadline, f"seeded {run}: deadline passed first"
            open_runs[log.conversation] = (run, deadline, expiry)
    now, mode = fixture.clock, None
    for step in fixture.steps:
        if isinstance(step, ClockStep):
            now = step.clock
        elif isinstance(step, HandlerStep):
            mode = step.handler
        else:
            exchange = step.exchange
            conversation = str(_conversation_of(exchange.request))
            run, deadline, expiry = open_runs.get(conversation, ("", math.inf, None))
            assert _touches(exchange) or not exchange.appended, (
                f"{exchange.request.path} at {now}: written before the lookup"
            )
            if expiry is not None and (now >= expiry or now > deadline):
                assert not _touches(exchange) or _ends_with_recovery(exchange, run), (
                    f"{exchange.request.path} at {now}: due recovery is not written"
                )
            for record in _parsed(exchange):
                event = record.event
                if isinstance(event, RunStarted):
                    expiry = None if mode is None else math.inf
                    if mode == "dead":
                        expiry = now + ttl
                    deadline = _deadline(event)
                    open_runs[conversation] = (event.run_id, deadline, expiry)
                    continue
                if not isinstance(event, RunFinished | RunError):
                    continue
                _, deadline, expiry = open_runs.pop(conversation)
                if not isinstance(event, RunError) or event.code not in (
                    _RECOVERY_CODES
                ):
                    continue
                assert expiry is not None, "a recovered run needs a handler mode"
                assert now >= expiry or now > deadline, "recovery is not due"
                cause = "turn_timeout" if deadline < expiry else "turn_lost"
                assert event.code == cause, f"{conversation} at {now}"


def _waiting(records: list[EventRecord]) -> set[str]:
    # CONTRACT.md §5.3.
    waiting: set[str] = set()
    for record in records:
        event = record.event
        if isinstance(event, Custom) and event.name in (TURN_QUEUED, TURN_DEQUEUED):
            turn = str((_object(event.value) or {}).get("turnId"))
            if event.name == TURN_QUEUED:
                waiting.add(turn)
            else:
                waiting.discard(turn)
        elif isinstance(event, RunStarted):
            waiting.discard(event.run_id)
    return waiting


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_acceptance_comes_after_due_recovery(path: Path) -> None:
    # CONTRACT.md §5.3 rule 11, §7.4.
    fixture = _load(path)
    limit = _limits(fixture)["queuedTurnsMax"]
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        response, body = exchange.response, _object(exchange.response.body)
        if response.status == 201 and body is not None:
            logs[str(body["id"])] = _Log(str(body["id"]), int(body["createdAt"]))
        conversation = _conversation_of(exchange.request)
        if conversation not in logs:
            continue
        log = logs[conversation]
        before = len(log.records)
        log.records.extend(_parsed(exchange))
        if response.error == "turn_queue_full":
            assert len(_waiting(log.records)) >= limit, exchange.request.path
        if body is None or body.get("created") is not True:
            continue
        turn = str(body["turnId"])
        first = next(
            n for n, record in enumerate(_records(exchange)) if turn in _ids_in(record)
        )
        for n, record in enumerate(log.records[before:]):
            if isinstance(record.event, RunError) and (
                record.event.code in _RECOVERY_CODES
            ):
                assert n < first, f"{exchange.request.path}: recovery comes first"
        assert len(_waiting(log.records[: before + first + 1])) <= limit


def _caller(fixture: HttpFixture, request: Request) -> str:
    callers = (fixture.app.callers if fixture.app else None) or {
        "tok-alice": "alice",
        "tok-bob": "bob",
    }
    token = str(_header(request.headers, "Authorization")).removeprefix("Bearer ")
    return callers[token]


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_orders_never_rest_on_a_minted_id(path: Path) -> None:
    # Minted ids have no known byte order, so no expectation may depend on one
    # (CONTRACT.md §7.2, §10).
    fixture = _load(path)
    minted = set(fixture.ids)
    logs = _seed_logs(fixture)
    owners = {seed.conversation.id: seed.conversation for seed in fixture.seed}
    scopes = {key: value.scope for key, value in owners.items()}
    callers = {key: value.caller for key, value in owners.items()}
    archived = {key for key, value in owners.items() if value.archived}
    for exchange in _exchanges(fixture):
        request, body = exchange.request, _object(exchange.response.body)
        conversation = _conversation_of(request)
        if exchange.response.status == 201 and body is not None:
            created = str(body["id"])
            logs[created] = _Log(created, int(body["createdAt"]))
            scopes[created] = str(body["scope"])
            callers[created] = _caller(fixture, request)
        if conversation in logs:
            logs[conversation].records.extend(_parsed(exchange))
        if body is None or exchange.response.status >= 300:
            continue
        if (listed := _array(body.get("conversations"))) is not None:
            ordered = [cast("dict[str, Any]", item) for item in listed]
        elif request.path.split("?", 1)[0] == "/conversations/current":
            caller = _caller(fixture, request)
            ordered = [
                {"id": key, "lastActiveAt": _last_active_at(log)}
                for key, log in logs.items()
                if callers[key] == caller
                and scopes[key] == body["scope"]
                and key not in archived
                and not _archived(log)
            ]
        else:
            continue
        for first in ordered:
            for second in ordered:
                tied = first["lastActiveAt"] == second["lastActiveAt"]
                if first is not second and tied:
                    assert first["id"] not in minted, (request.path, first["id"])


def _archived(log: _Log) -> bool:
    return any(
        isinstance(record.event, Custom) and record.event.name == CONVERSATION_ARCHIVED
        for record in log.records
    )


@dataclass
class _Owned:
    log: _Log
    caller: str
    scope: str
    archived: bool

    def key(self) -> tuple[int, bytes]:
        # CONTRACT.md §7.2.
        return _last_active_at(self.log), self.log.conversation.encode()


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_lists_hold_what_the_caller_sees(path: Path) -> None:
    # CONTRACT.md §7.2.
    fixture = _load(path)
    denied = set((fixture.app.denied_scopes if fixture.app else None) or [])
    owned = {
        seed.conversation.id: _Owned(
            log,
            seed.conversation.caller,
            seed.conversation.scope,
            bool(seed.conversation.archived),
        )
        for seed, log in zip(fixture.seed, _seed_logs(fixture).values(), strict=True)
    }
    cursors: dict[str, tuple[int, bytes]] = {}
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        body = _object(response.body)
        conversation = _conversation_of(request)
        if conversation in owned:
            owned[conversation].log.records.extend(_parsed(exchange))
        route = request.path.split("?", 1)[0]
        lists = route in ("/conversations", "/conversations/current")
        if not lists or not 200 <= response.status < 300 or body is None:
            continue
        caller = _caller(fixture, request)
        query = dict(parse_qsl(request.path.partition("?")[2]))
        ordered = sorted(
            (
                item
                for item in owned.values()
                if item.caller == caller
                and (item.archived or _archived(item.log))
                == (query.get("archived") == "true")
            ),
            key=_Owned.key,
            reverse=True,
        )
        if route == "/conversations/current" and response.status in (200, 201):
            scope = query.get("scope") or str((_object(request.body) or {})["scope"])
            first = [item for item in ordered if item.scope == scope][:1]
            if response.status == 201:
                assert not first, f"{route}: one exists in {scope}"
            else:
                assert [item.log.conversation for item in first] == [body["id"]]
        if response.status == 201:
            owned[str(body["id"])] = _Owned(
                _Log(str(body["id"]), int(body["createdAt"])),
                caller,
                str(body["scope"]),
                archived=False,
            )
        listed = _array(body.get("conversations"))
        if listed is None:
            continue
        scope = query.get("scope")
        expected = [
            item
            for item in ordered
            if item.scope == scope or (scope is None and item.scope not in denied)
        ]
        if "cursor" in query:
            last = cursors[query["cursor"]]
            expected = [item for item in expected if item.key() < last]
        ids = [item.log.conversation for item in expected]
        assert [item["id"] for item in listed] == ids[: len(listed)], request.path
        if "nextCursor" in body:
            last = (
                expected[len(listed) - 1].key()
                if listed
                else cursors.get(query.get("cursor", ""), (math.inf, b""))
            )
            cursors[str(body["nextCursor"])] = cast("tuple[int, bytes]", last)
        else:
            assert len(listed) == len(ids), f"{request.path}: a page is missing"


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_pages_hold_at_most_their_limit(path: Path) -> None:
    # CONTRACT.md §2.7, §7.0.
    fixture = _load(path)
    limits = _limits(fixture)
    for exchange in _exchanges(fixture):
        body = _object(exchange.response.body)
        if body is None:
            continue
        query = dict(parse_qsl(exchange.request.path.partition("?")[2]))
        for key, default, maximum in (
            ("events", 100, limits["eventsPageMax"]),
            ("conversations", 20, limits["conversationsPageMax"]),
        ):
            page = _array(body.get(key))
            if page is None:
                continue
            limit = min(int(query.get("limit", min(default, maximum))), maximum)
            assert len(page) <= limit, exchange.request.path


def _es_number(value: float) -> str:
    # ECMAScript's Number::toString (RFC 8785 §3.2.2.3).
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    mantissa, _, exponent = repr(abs(value)).partition("e")
    whole, _, fraction = mantissa.partition(".")
    spelled = whole + fraction
    digits = spelled.lstrip("0")
    point = len(whole) + int(exponent or 0) - (len(spelled) - len(digits))
    digits = digits.rstrip("0")
    if len(digits) <= point <= 21:
        return sign + digits + "0" * (point - len(digits))
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * -point + digits
    tail = "." + digits[1:] if len(digits) > 1 else ""
    return f"{sign}{digits[0]}{tail}e{'+' if point > 0 else '-'}{abs(point - 1)}"


def _jcs(value: Any) -> str:
    # RFC 8785: keys sorted by UTF-16 code units, every number a double.
    if (members := _object(value)) is not None:
        keys = sorted(members, key=lambda key: key.encode("utf-16-be"))
        return "{" + ",".join(f"{_jcs(key)}:{_jcs(members[key])}" for key in keys) + "}"
    if (items := _array(value)) is not None:
        return "[" + ",".join(_jcs(item) for item in items) + "]"
    if isinstance(value, int | float) and not isinstance(value, bool):
        return _es_number(float(value))
    return json.dumps(value, ensure_ascii=False)


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("application/json", True),
        ("APPLICATION/JSON; Charset=UTF-8", True),
        ('application/json;charset="utf-8"', True),
        ('application/json; charset="utf\\-8"', True),
        ("application/json;", True),
        ("application/json; ; charset=utf-8", True),
        ('application/json; charset="utf-8', False),
        ('application/json; "charset"=utf-8', False),
        ("application/json; charset = utf-8", False),
        ("application/json; charset=latin-1", False),
        ("application/json; charset=utf-8; v=1", False),
        ("application/json; charset", False),
        ("application/problem+json", False),
    ],
)
def test_media_type_is_json_parses_as_rfc_9110(
    content_type: str, expected: bool
) -> None:
    assert media_type_is_json(content_type) is expected


def test_jcs_sorts_keys_and_keeps_true_apart_from_one() -> None:
    assert _jcs({"b": [1, True], "a": {"d": "x", "c": None}}) == (
        '{"a":{"c":null,"d":"x"},"b":[1,true]}'
    )
    assert _jcs({"short": 1}) != _jcs({"short": True})


def test_jcs_writes_numbers_as_rfc_8785_does() -> None:
    # The ECMAScript number forms of RFC 8785 §3.2.2.3.
    samples = [
        (0.0, "0"),
        (-0.0, "0"),
        (1.0, "1"),
        (1.5, "1.5"),
        (-1.5, "-1.5"),
        (0.001, "0.001"),
        (1e-6, "0.000001"),
        (1e-7, "1e-7"),
        (1e20, "100000000000000000000"),
        (1e21, "1e+21"),
        (9007199254740992.0, "9007199254740992"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        (5e-324, "5e-324"),
        (333333333.3333333, "333333333.3333333"),
        (123456.789, "123456.789"),
    ]
    for value, written in samples:
        assert _jcs(value) == written, written
    assert _jcs(5) == _jcs(5.0)
    assert _jcs(9007199254740993) == _jcs(9007199254740992)
    assert json_size({"n": 1.5}) == len('{"n":1.5}')


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_intent_labels_follow_the_capabilities(path: Path) -> None:
    # CONTRACT.md §4.1, §7.4.
    fixture = _load(path)
    listed = (fixture.app.capabilities if fixture.app else None) or {}
    scopes = {seed.conversation.id: seed.conversation.scope for seed in fixture.seed}
    for exchange in _exchanges(fixture):
        request, body = exchange.request, _object(exchange.response.body)
        if exchange.response.status == 201 and body is not None:
            scopes[str(body["id"])] = str(body["scope"])
        if not request.path.endswith("/intents") or body is None:
            continue
        if body.get("created") is not True:
            continue
        sent = _object(_parse(_raw(request)))
        assert sent is not None
        scope = scopes[str(_conversation_of(request))]
        offered = listed.get(scope, {}).get(_caller(fixture, request), [])
        same = [item for item in offered if item.intent == sent["intent"]]
        args = _jcs(sent.get("args", {}))
        exact = [item for item in same if _jcs(item.args or {}) == args]
        label = next((item.label for item in exact + same), None)
        infos = [
            _run_info(record.event, str(body["turnId"])) for record in _parsed(exchange)
        ]
        found = [info for info in infos if info is not None]
        assert found, request.path
        for info in found:
            assert isinstance(info, IntentSource), request.path
            assert info.label == label, (request.path, info.client_turn_id)


def _run_info(event: Any, turn: str) -> Any:
    if isinstance(event, RunStarted) and event.run_id == turn:
        return event.metadata.tack_kit
    if isinstance(event, Custom) and event.name == TURN_QUEUED:
        value = TurnQueuedValue.model_validate_json(json.dumps(event.value))
        return value.info if value.turn_id == turn else None
    return None


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_settings_stay_within_the_contract(path: Path) -> None:
    # CONTRACT.md §2.7.
    fixture = _load(path)
    settings = fixture.settings
    limits = _limits(fixture)
    durations = {"turnMaxSeconds", "turnDefaultSeconds", "turnRequestMaxSeconds"}
    for key, value in ((settings.limits if settings else None) or {}).items():
        assert value > 0, key
        if key not in durations:
            assert value <= DEFAULT_LIMITS.get(key, value), f"{key} is raised"
    assert limits["turnMaxSeconds"] <= TURN_SECONDS_MAX
    for key in ("turnDefaultSeconds", "turnRequestMaxSeconds"):
        assert limits.get(key, 1) <= limits["turnMaxSeconds"], key
    if settings is not None and settings.lease_ttl_ms is not None:
        assert settings.lease_ttl_ms > 0


def test_stream_body_matches_without_retry_and_comments() -> None:
    # CONTRACT.md §10.
    fixture = _load(FIXTURES_DIR / "http/events-and-stream.json")
    texts = [
        exchange.response.body_text
        for exchange in _exchanges(fixture)
        if exchange.response.body_text is not None
    ]
    framed = next(text for text in texts if text)
    keepalive = framed.replace("\n\nid: ", "\n\n: keepalive\n\nid: ", 1)

    assert keepalive != framed
    assert _stream_frames("retry: 3000\n\n" + keepalive) == framed
    assert _stream_frames("retry: 3000\n\n") == ""
    assert list(_frames("retry: 3000\n\n: keepalive\n\n")) == []


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_ids_are_listed_in_order_of_first_appearance(path: Path) -> None:
    # CONTRACT.md §10, §2.9 rule 4.
    fixture = _load(path)
    conversations = {seed.conversation.id for seed in fixture.seed}
    seeded = {
        log.conversation: set(
            _ids_in([json.loads(r.model_dump_json()) for r in log.records])
        )
        for log in _seed_logs(fixture).values()
    }
    minted: list[str] = []
    for exchange in _exchanges(fixture):
        known = conversations | seeded.get(
            str(_conversation_of(exchange.request)), set()
        )
        body = exchange.response.body
        used = list(_ids_in(_records(exchange)))
        if isinstance(body, dict):
            used += _ids_in([body])
        for value in used:
            if value not in known and value not in minted:
                minted.append(value)

    assert minted == fixture.ids
    # CONTRACT.md §2.3.
    assert "current" not in conversations | set(fixture.ids)


_ID_KEYS = {"id", "turnId", "runId", "threadId", "messageId", "toolCallId", "cardId"}
# App names, not ids the server mints.
_APP_KEYS = {"actions", "capabilities", "limits"}


def _ids_in(values: Any) -> Iterator[str]:
    for key, value in (_object(values) or {}).items():
        if key in _APP_KEYS:
            continue
        if key in _ID_KEYS and isinstance(value, str):
            yield value
        else:
            yield from _ids_in(value)
    for value in _array(values) or []:
        yield from _ids_in(value)


def _turn_bodies(path: Path) -> Iterator[tuple[int, Any]]:
    for exchange in _exchanges(_load(path)):
        request = exchange.request
        if request.path.endswith("/turns") and _has_body(request):
            try:
                yield exchange.response.status, _parse(_raw(request))
            except _BrokenError:
                continue


def test_body_rules_cases_sit_on_the_limits() -> None:
    cases = list(_turn_bodies(FIXTURES_DIR / "http/body-rules.json"))
    depths = [
        (status, depth(body)) for status, body in cases if "Depth" in body["text"]
    ]
    sizes = [
        (status, json_size(body["pageContext"]))
        for status, body in cases
        if isinstance(body.get("pageContext"), dict) and "note" in body["pageContext"]
    ]

    newlines = [
        (status, json_size(body["pageContext"]))
        for status, body in cases
        if "\n" in str((_object(body.get("pageContext")) or {}).get("note"))
    ]

    assert depths == [(202, 32), (422, 33)]
    assert sizes == [(202, 16384), (422, 16385)] * 2 + [
        (202, 16384),
        (202, 16384),
        (422, 16385),
    ]
    # CONTRACT.md §2.5.
    assert newlines == [(202, 16384), (422, 16385)]


def test_limits_cases_sit_on_the_lowered_limits() -> None:
    cases = list(_turn_bodies(FIXTURES_DIR / "http/limits.json"))

    assert [(status, len(body["text"])) for status, body in cases[:2]] == [
        (202, 10),
        (422, 11),
    ]
    assert [(status, json_size(body["pageContext"])) for status, body in cases[2:]] == [
        (202, 16),
        (422, 17),
    ]


def test_json_size_counts_compact_utf8_bytes() -> None:
    samples: list[Any] = [
        {"a": [1, True, None, "x\n" + chr(0xE9) + chr(0x1F600) + "/\t"]},
        {"k": "abcdefgh"},
        [],
        {"e": {}},
    ]
    for value in samples:
        assert json_size(value) == len(_compact(value).encode())


def test_create_window_retry_after_counts_from_created_at() -> None:
    # CONTRACT.md §2.7.
    fixture = _load(FIXTURES_DIR / "http/create-window.json")
    callers = {"Bearer tok-alice": "alice", "Bearer tok-bob": "bob"}
    limit = _limits(fixture)["conversationsCreatePerMinute"]
    created: dict[str, dict[str, int]] = {"alice": {}, "bob": {}}
    now = fixture.clock
    for step in fixture.steps:
        if isinstance(step, ClockStep):
            now = step.clock
            continue
        if not isinstance(step, ExchangeStep):
            continue
        request, response = step.exchange.request, step.exchange.response
        caller = callers[str(_header(request.headers, "Authorization"))]
        counted = sorted(at for at in created[caller].values() if now - at < 60_000)
        body = _object(response.body)
        if response.status == 201:
            assert body is not None
            assert len(counted) < limit
            created[caller][str(body["id"])] = int(body["createdAt"])
        elif response.error == "rate_limited":
            assert len(counted) >= limit
            wait = counted[len(counted) - limit] + 60_000 - now
            assert _header(response.headers, "Retry-After") == str(-(-wait // 1000))
