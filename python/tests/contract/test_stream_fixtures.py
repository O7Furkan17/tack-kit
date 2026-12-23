import json
import re
from pathlib import Path
from typing import Any

import pytest

from tack_kit.contract import EventRecord
from tack_kit.contract.stream_fixtures import STREAM_SUFFIX

STREAM_DIR = Path(__file__).resolve().parents[3] / "contract" / "fixtures" / "stream"
STREAM_FILES = sorted(STREAM_DIR.glob(f"*{STREAM_SUFFIX}"))

# CONTRACT.md §8.3.
SEQ_ID = re.compile(r"[1-9][0-9]{0,15}")
SEQ_MAX = 2**53 - 1


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _seq(frame_id: str | None) -> int | None:
    if frame_id is None or SEQ_ID.fullmatch(frame_id) is None:
        return None
    seq = int(frame_id)
    return seq if seq <= SEQ_MAX else None


def _event(data: str) -> Any:
    try:
        return json.loads(data)
    except json.JSONDecodeError:
        return None


@pytest.mark.parametrize("path", [pytest.param(p, id=p.name) for p in STREAM_FILES])
def test_record_frames_carry_contract_events(path: Path) -> None:
    fixture = _load(path)

    assert fixture["description"]
    assert fixture["chunks"]
    for frame in fixture["frames"]:
        # Null means a protocol error.
        assert frame["seq"] == _seq(frame.get("id")), frame
        event = _event(frame["data"])
        if event is None:
            continue
        # A frame without a seq is validated with 1.
        record = {"seq": frame["seq"] or 1, "event": event}
        EventRecord.model_validate_json(json.dumps(record))
