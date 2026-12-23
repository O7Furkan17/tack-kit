"""Rebuilding a conversation's rows from its log, as an import does."""

import json
from pathlib import Path

import pytest

from tack_kit.contract import EventRecord
from tack_kit.log.guard import LogViolationError
from tack_kit.store.rebuild import rebuild

VALID = Path(__file__).resolve().parents[3] / "contract" / "fixtures" / "valid"


def records(name: str, upto: int | None = None) -> list[EventRecord]:
    lines = (VALID / f"{name}.records.jsonl").read_text(encoding="utf-8").splitlines()
    parsed = [EventRecord.model_validate(json.loads(line)) for line in lines if line]
    return parsed if upto is None else parsed[:upto]


def test_steered_turns_run_with_their_run_and_end_with_it() -> None:
    mid = rebuild(records("steer-mid-run", 18), caller_id="u", created_at=0)
    assert {t: r.status for t, r in mid.turns.items()} == {
        "t1": "running",
        "t2": "running",
        "t3": "running",
        "t4": "queued",
    }
    assert mid.open_run_seq == 1
    assert (mid.turns["t2"].text, mid.turns["t4"].text) == ("Use bullet points.", None)
    end = rebuild(records("steer-mid-run"), caller_id="u", created_at=0)
    assert {t: r.status for t, r in end.turns.items()} == dict.fromkeys(
        ("t1", "t2", "t3", "t4"), "succeeded"
    )
    assert end.open_run_seq is None
    assert end.last_active_at == 1764000000500


def test_a_log_with_gaps_in_its_seqs_is_refused() -> None:
    log = records("steer-mid-run", 6)
    shifted = [r.model_copy(update={"seq": r.seq * 10}) for r in log]
    with pytest.raises(LogViolationError) as raised:
        rebuild(shifted, caller_id="u", created_at=0)
    assert raised.value.rule == "seq"


def test_appends_that_share_a_millisecond_need_their_starts() -> None:
    log = records("send-now-sends-the-queue-together", 11)
    queued_at = log[9].event.timestamp
    log[10] = log[10].model_copy(
        update={"event": log[10].event.model_copy(update={"timestamp": queued_at})}
    )
    with pytest.raises(LogViolationError) as raised:
        rebuild(log, caller_id="u", created_at=0)
    assert raised.value.rule == "sent_now"
    rebuilt = rebuild(log, caller_id="u", created_at=0, append_starts={11})
    assert rebuilt.turns["t3"].status == "queued"
