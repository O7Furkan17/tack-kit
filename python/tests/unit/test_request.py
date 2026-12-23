"""Reading a request body: its media type, nesting depth, and JSON that a model
alone accepts."""

import pytest

from tack_kit.api.request import depth_ok, media_type_ok, parse_json
from tack_kit.contract import SubmitTurn
from tack_kit.errors import TackKitError

BS = chr(92)


@pytest.mark.parametrize(
    ("body", "ok"),
    [
        (b"[[[]]]", True),
        (b"[[[[]]]]", False),
        (b'{"a":{"b":[]}}', True),
        (b'{"a":{"b":[{}]}}', False),
        (b'"[[[[[[["', True),
        (b'["' + BS.encode() + b'"[[[[["]', True),
        (b'["' + BS.encode() * 2 + b'",[[[]]]]', False),
    ],
)
def test_depth_counts_containers_outside_strings(body: bytes, ok: bool) -> None:
    assert depth_ok(body, 3) is ok


@pytest.mark.parametrize(
    "page_context",
    [
        '{"a":1,"a":1}',
        '{"a":{"b":1,"b":2}}',
        '{"a":"x' + BS + 'u0000"}',
        '{"a' + BS + 'u0000":1}',
        '{"a":"' + BS + 'ud800"}',
        '{"a":[NaN]}',
    ],
)
def test_json_a_model_would_take_is_refused(page_context: str) -> None:
    body = '{"clientTurnId":"k1","text":"Hi","pageContext":' + page_context + "}"
    with pytest.raises(TackKitError) as raised:
        parse_json(body.encode(), SubmitTurn, 32)
    assert raised.value.code == "invalid_request"


def test_a_plain_body_parses() -> None:
    body = b'{"clientTurnId":"k1","text":"Hi","pageContext":{"a":[1,"x"]}}'
    assert parse_json(body, SubmitTurn, 32).page_context == {"a": [1, "x"]}


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("application/json", True),
        ("Application/JSON; CHARSET=Utf-8", True),
        ('application/json; charset="utf-8"', True),
        ("application/json; charset=utf-16", False),
        ("application/json;charset=utf-8;", True),
        ("application/json; ;", True),
        ("application/json; charset=utf-8; charset=utf-8", False),
        ("application/json; v=1", False),
        ('application/json; charset="utf-8', False),
        ("text/json", False),
    ],
)
def test_the_media_type(value: str, ok: bool) -> None:
    assert media_type_ok([value]) is ok
    assert media_type_ok([value, value]) is False
