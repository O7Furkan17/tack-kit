"""The bytes the server writes for records, event pages and stream frames."""

import json
from pathlib import Path
from typing import Any

import pytest
from contract_schema import CONTRACT_DIR
from pydantic import TypeAdapter

from tack_kit.api.sse import KEEPALIVE, record_frame, retry_block
from tack_kit.contract import ChatEvent, EventRecord, EventsPage
from tack_kit.contract.fixtures import VALID_SUFFIX
from tack_kit.log.serialize import event_json, events_page_json, record_json

FIXTURES_DIR = CONTRACT_DIR / "fixtures"
VALID_FILES = sorted((FIXTURES_DIR / "valid").glob(f"*{VALID_SUFFIX}"))
EVENT: TypeAdapter[ChatEvent] = TypeAdapter(ChatEvent)


def _records(path: Path) -> list[tuple[bytes, EventRecord]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [(line.encode(), EventRecord.model_validate_json(line)) for line in lines]


@pytest.mark.parametrize("path", VALID_FILES, ids=lambda path: path.name)
def test_a_record_is_its_seq_around_the_stored_event_bytes(path: Path) -> None:
    for line, record in _records(path):
        assert record_json(record.seq, event_json(record.event)) == line


@pytest.mark.parametrize("path", VALID_FILES, ids=lambda path: path.name)
@pytest.mark.parametrize("has_more", [False, True])
@pytest.mark.parametrize("archived", [False, True])
def test_an_events_page_equals_the_model_written_whole(
    path: Path, has_more: bool, archived: bool
) -> None:
    records = [record for _, record in _records(path)]
    page = EventsPage(
        events=records, has_more=has_more, last_seq=len(records), archived=archived
    )

    written = events_page_json(
        [(record.seq, event_json(record.event)) for record in records],
        has_more=has_more,
        last_seq=len(records),
        archived=archived,
    )

    assert written == page.model_dump_json().encode()


def test_an_empty_events_page_equals_the_model() -> None:
    page = EventsPage(events=[], has_more=False, last_seq=7, archived=False)

    written = events_page_json([], has_more=False, last_seq=7, archived=False)

    assert written == page.model_dump_json().encode()


def _stream_fixture(name: str) -> dict[str, Any]:
    path = FIXTURES_DIR / "stream" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_frames_equal_the_recorded_stream_byte_for_byte() -> None:
    fixture = _stream_fixture("record-frames")
    frames = {
        frame["seq"]: event_json(EVENT.validate_json(frame["data"]))
        for frame in fixture["frames"]
    }

    for frame in fixture["frames"]:
        assert frames[frame["seq"]] == frame["data"].encode()
    written = (
        retry_block(3000)
        + record_frame(41, frames[41])
        + KEEPALIVE
        + record_frame(42, frames[42])
        + record_frame(43, frames[43])
    )
    assert written == "".join(fixture["chunks"]).encode()


@pytest.mark.parametrize("line_break", [b"\n", b"\r"])
def test_a_frame_refuses_event_bytes_that_span_lines(line_break: bytes) -> None:
    with pytest.raises(ValueError, match="one line"):
        record_frame(1, b'{"type":"CUSTOM",' + line_break + b'"name":"a.b"}')
