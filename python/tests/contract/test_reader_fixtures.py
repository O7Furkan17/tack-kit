import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tack_kit.contract import EventRecord
from tack_kit.contract.fixtures import VALID_SUFFIX
from tack_kit.contract.reader_fixtures import TIMELINE_SUFFIX, TOLERANCE_SUFFIX
from tack_kit.log.clean import CleanStarts

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "contract" / "fixtures"
TOLERANCE_FILES = sorted((FIXTURES_DIR / "tolerance").glob(f"*{TOLERANCE_SUFFIX}"))
TIMELINE_FILES = sorted((FIXTURES_DIR / "valid").glob(f"*{TIMELINE_SUFFIX}"))
RESULTS = {"applied", "skipped", "duplicate", "gap", "invalid", "unknown"}


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _by_name(paths: list[Path]) -> list[Any]:
    return [pytest.param(path, id=path.name) for path in paths]


def test_every_valid_log_has_expected_timelines() -> None:
    logs = {
        p.name.removesuffix(VALID_SUFFIX)
        for p in FIXTURES_DIR.glob(f"valid/*{VALID_SUFFIX}")
    }
    timelines = {p.name.removesuffix(TIMELINE_SUFFIX) for p in TIMELINE_FILES}
    assert logs == timelines


@pytest.mark.parametrize("path", _by_name(TIMELINE_FILES))
def test_checkpoints_follow_their_log(path: Path) -> None:
    log = path.with_name(path.name.removesuffix(TIMELINE_SUFFIX) + VALID_SUFFIX)
    last_seq = len(log.read_text(encoding="utf-8").splitlines())
    seqs = [checkpoint["afterSeq"] for checkpoint in _load(path)["checkpoints"]]

    assert seqs == sorted(set(seqs))
    assert seqs[-1] == last_seq
    for checkpoint in _load(path)["checkpoints"]:
        assert checkpoint["timeline"]["cursor"] == checkpoint["afterSeq"]


@pytest.mark.parametrize("path", _by_name(TOLERANCE_FILES))
def test_tolerance_steps_are_well_formed(path: Path) -> None:
    fixture = _load(path)

    assert fixture["description"]
    assert fixture["steps"]
    for step in fixture["steps"]:
        assert step["result"] in RESULTS
        assert isinstance(step["reported"], bool)
        assert isinstance(step["app"], bool)


@pytest.mark.parametrize("path", _by_name(TOLERANCE_FILES))
def test_records_a_reader_cannot_use_are_rejected_by_the_models(path: Path) -> None:
    # What a lenient reader refuses, a server must never write.
    for step in _load(path)["steps"]:
        if step["result"] not in ("invalid", "unknown"):
            continue
        with pytest.raises(ValidationError):
            EventRecord.model_validate_json(json.dumps(step["record"]))


@pytest.mark.parametrize("path", _by_name(TIMELINE_FILES))
def test_the_server_finds_the_clean_starts_read_off_by_hand(path: Path) -> None:
    # CONTRACT.md §7.6.
    log = path.with_name(path.name.removesuffix(TIMELINE_SUFFIX) + VALID_SUFFIX)
    starts = CleanStarts()
    for line in log.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        starts.add(record["seq"], json.dumps(record["event"]).encode())
    assert starts.clean == _load(path)["cleanStarts"]
