import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from tack_kit.contract import Health

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[3] / "contract/schema/contract.schema.json"
    ).read_text(encoding="utf-8")
)
HEALTH: Validator = Draft202012Validator(
    {
        "$schema": _SCHEMA["$schema"],
        "$id": _SCHEMA["$id"],
        "$defs": _SCHEMA["$defs"],
        "$ref": "#/$defs/Health",
    }
)

# CONTRACT.md §13.
DEFAULT_LIMITS: dict[str, Any] = {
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
# CONTRACT.md §7.8.
OFF_BY_DEFAULT = [
    "activeTurnsMaxPerCaller",
    "conversationsCreatePerMinute",
    "streamsMaxPerCaller",
    "turnRequestMaxSeconds",
]
# CONTRACT.md §2.7.
DURATIONS = ["turnMaxSeconds", "turnDefaultSeconds", "turnRequestMaxSeconds"]
DAY = 86_400


def _health(limits: dict[str, Any]) -> dict[str, Any]:
    return {"status": "ok", "contract": "0.1.0", "limits": limits}


def _model_accepts(body: dict[str, Any]) -> bool:
    try:
        Health.model_validate_json(json.dumps(body))
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize(
    ("limits", "accepted"),
    [
        pytest.param(DEFAULT_LIMITS, True, id="optional-limits-off"),
        pytest.param(
            {**DEFAULT_LIMITS, **dict.fromkeys(OFF_BY_DEFAULT, 20)},
            True,
            id="optional-limits-on",
        ),
        *(
            pytest.param({**DEFAULT_LIMITS, key: None}, False, id=f"{key}-null")
            for key in OFF_BY_DEFAULT
        ),
        *(
            pytest.param({**DEFAULT_LIMITS, key: 0}, False, id=f"{key}-zero")
            for key in OFF_BY_DEFAULT
        ),
        *(
            pytest.param(
                {k: v for k, v in DEFAULT_LIMITS.items() if k != key},
                False,
                id=f"{key}-missing",
            )
            for key in ("eventsPageMax", "turnDefaultSeconds")
        ),
        # CONTRACT.md §2.7.
        *(
            pytest.param(
                {**DEFAULT_LIMITS, key: seconds},
                seconds == DAY,
                id=f"{key}-{seconds}",
            )
            for key in DURATIONS
            for seconds in (DAY, DAY + 1)
        ),
    ],
)
def test_models_and_schema_agree_on_health_limits(
    limits: dict[str, Any], accepted: bool
) -> None:
    body = _health(limits)

    assert _model_accepts(body) is accepted
    assert HEALTH.is_valid(body) is accepted


def test_a_limit_that_is_off_is_left_out_of_health() -> None:
    health = Health.model_validate_json(json.dumps(_health(DEFAULT_LIMITS)))

    assert json.loads(health.model_dump_json()) == _health(DEFAULT_LIMITS)
