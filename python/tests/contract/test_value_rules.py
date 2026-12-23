import json

import pytest
from contract_schema import schema_validator
from pydantic import ValidationError

from tack_kit.contract import (
    Conversation,
    CreateConversation,
    EventRecord,
    Health,
    SubmitIntent,
    SubmitTurn,
    WireModel,
)

_CARD = (
    '{"seq":1,"event":{"type":"ACTIVITY_SNAPSHOT","timestamp":0,"messageId":"c1",'
    '"activityType":"confirm","content":{"state":"open","actions":[{"id":"yes",'
    '"label":"Yes","role":"primary"}],"data":{"n":%s}}}}'
)

# `%s` marks where a number goes (CONTRACT.md §2.2).
APP_JSON: dict[str, tuple[type[WireModel], str]] = {
    "custom-value": (
        EventRecord,
        '{"seq":1,"event":{"type":"CUSTOM","timestamp":0,"name":"acme.x",'
        '"value":{"list":[%s]}}}',
    ),
    "card-data": (EventRecord, _CARD),
    "intent-args": (
        SubmitIntent,
        '{"clientTurnId":"k1","intent":"go","args":{"n":%s}}',
    ),
    "page-context": (
        SubmitTurn,
        '{"clientTurnId":"k1","text":"Hi","pageContext":{"n":%s}}',
    ),
    "conversation-context": (CreateConversation, '{"scope":"help","context":{"n":%s}}'),
}

# CONTRACT.md §2.5.
NOT_JSON = ["NaN", "Infinity", "-Infinity"]
# Valid JSON that a parser reads as infinity (CONTRACT.md §2.5).
OVERFLOW = ["1e400", "-1e400"]
# CONTRACT.md §2.4.
UNSAFE = [
    "9007199254740992",
    "-9007199254740992",
    "18446744073709551616",
    "9007199254740992.0",
    "1e20",
    # A double holds it as 9007199254740994.
    "9007199254740993.5",
]
SAFE = ["0", "9007199254740991", "-9007199254740991", "1.5", "1.0", "1e-7"]


def _model_accepts(model: type[WireModel], text: str) -> bool:
    try:
        model.model_validate_json(text)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("field", APP_JSON)
@pytest.mark.parametrize("number", NOT_JSON)
def test_app_json_refuses_numbers_that_are_not_json(field: str, number: str) -> None:
    model, template = APP_JSON[field]

    assert not _model_accepts(model, template % number)


@pytest.mark.parametrize("field", APP_JSON)
@pytest.mark.parametrize("number", OVERFLOW)
def test_models_and_schema_refuse_numbers_that_overflow(
    field: str, number: str
) -> None:
    model, template = APP_JSON[field]
    text = template % number

    assert not _model_accepts(model, text)
    assert not schema_validator(model.__name__).is_valid(json.loads(text))


@pytest.mark.parametrize("field", APP_JSON)
@pytest.mark.parametrize(
    ("number", "accepted"),
    [*((number, False) for number in UNSAFE), *((number, True) for number in SAFE)],
)
def test_models_and_schema_agree_on_whole_numbers_in_app_json(
    field: str, number: str, accepted: bool
) -> None:
    model, template = APP_JSON[field]
    text = template % number

    assert _model_accepts(model, text) is accepted
    assert schema_validator(model.__name__).is_valid(json.loads(text)) is accepted


_LIMITS_JSON = (
    '{"bodyMaxBytes":65536,"textMaxChars":4000,"jsonMaxBytes":16384,'
    '"jsonMaxDepth":32,"queuedTurnsMax":%s,"activeTurnsMaxPerCaller":10,'
    '"conversationsCreatePerMinute":10,"streamsMaxPerCaller":10,'
    '"eventsPageMax":500,"conversationsPageMax":100,"turnMaxSeconds":7200,'
    '"turnDefaultSeconds":600,"turnRequestMaxSeconds":900,"streamMaxSeconds":300}'
)

# `%s` marks where the number goes.
INTEGER_FIELDS: dict[str, tuple[type[WireModel], str]] = {
    "record-seq": (
        EventRecord,
        '{"seq":%s,"event":{"type":"CUSTOM","timestamp":0,"name":"acme.x","value":1}}',
    ),
    "event-timestamp": (
        EventRecord,
        '{"seq":1,"event":{"type":"CUSTOM","timestamp":%s,"name":"acme.x","value":1}}',
    ),
    "conversation-last-seq": (
        Conversation,
        '{"id":"c1","scope":"help","archived":false,"lastSeq":%s,"createdAt":0,'
        '"lastActiveAt":0}',
    ),
    "conversation-open-run-seq": (
        Conversation,
        '{"id":"c1","scope":"help","archived":false,"lastSeq":9007199254740991,'
        '"openRunSeq":%s,"createdAt":0,"lastActiveAt":0}',
    ),
    "health-limit": (
        Health,
        '{"status":"ok","contract":"0.1.0","limits":' + _LIMITS_JSON + "}",
    ),
}


@pytest.mark.parametrize("field", INTEGER_FIELDS)
@pytest.mark.parametrize(
    ("number", "accepted"),
    [
        ("1", True),
        ("1.0", True),
        ("1e0", True),
        ("10E-1", True),
        ("1.5", False),
        ("1e-7", False),
        ("9007199254740992.0", False),
        ("9007199254740993.5", False),
    ],
)
def test_models_and_schema_agree_on_integer_fields(
    field: str, number: str, accepted: bool
) -> None:
    # CONTRACT.md §2.4.
    model, template = INTEGER_FIELDS[field]
    text = template % number

    assert _model_accepts(model, text) is accepted
    assert schema_validator(model.__name__).is_valid(json.loads(text)) is accepted


_CONVERSATION = {
    "id": "c1",
    "scope": "help-panel",
    "archived": False,
    "lastSeq": 13,
    "createdAt": 1_763_999_990_000,
    "lastActiveAt": 1_764_000_005_000,
}


@pytest.mark.parametrize(
    ("change", "accepted"),
    [
        ({"openRunSeq": 13}, True),
        ({"openRunSeq": 14}, False),
        ({"lastActiveAt": _CONVERSATION["createdAt"]}, True),
        ({"lastActiveAt": 1_763_999_989_999}, False),
    ],
    ids=["open-run-at-last-seq", "open-run-after-last-seq", "active-at-creation",
         "active-before-creation"],
)  # fmt: skip
def test_conversation_keeps_its_derived_order(
    change: dict[str, int], accepted: bool
) -> None:
    # JSON Schema cannot compare two fields (CONTRACT.md §7.1).
    body = {**_CONVERSATION, **change}

    assert _model_accepts(Conversation, json.dumps(body)) is accepted
    assert schema_validator("Conversation").is_valid(body)


_LIMITS = {
    "bodyMaxBytes": 65536,
    "textMaxChars": 4000,
    "jsonMaxBytes": 16384,
    "jsonMaxDepth": 32,
    "queuedTurnsMax": 5,
    "activeTurnsMaxPerCaller": 10,
    "conversationsCreatePerMinute": 10,
    "streamsMaxPerCaller": 10,
    "eventsPageMax": 500,
    "conversationsPageMax": 100,
    "turnMaxSeconds": 7200,
    "turnDefaultSeconds": 600,
    "streamMaxSeconds": 300,
}


@pytest.mark.parametrize(
    ("version", "accepted"),
    [
        ("999999999999999.0.0", True),
        ("0.999999999999999.0", True),
        ("1000000000000000.0.0", False),
        ("0.1.1000000000000000", False),
    ],
)
def test_version_parts_have_at_most_15_digits(version: str, accepted: bool) -> None:
    # CONTRACT.md §1.3.
    body = {"status": "ok", "contract": version, "limits": _LIMITS}

    assert _model_accepts(Health, json.dumps(body)) is accepted
    assert schema_validator("Health").is_valid(body) is accepted
