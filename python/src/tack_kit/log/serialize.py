"""The bytes the server writes for events, records and event pages.

An event is serialized once, so every route sends the same bytes for a record
(CONTRACT.md §8.8).
"""

from collections.abc import Iterable

from pydantic import JsonValue
from pydantic_core import to_json

from tack_kit.contract import ChatEvent


def event_json(event: ChatEvent) -> bytes:
    """Serialize an event as the log stores it: compact JSON on one line."""
    return event.model_dump_json().encode()


def record_json(seq: int, data: bytes) -> bytes:
    """Write a record around stored event bytes, as `EventRecord` does."""
    return b'{"seq":%d,"event":%b}' % (seq, data)


def events_page_json(
    records: Iterable[tuple[int, bytes]],
    *,
    has_more: bool,
    last_seq: int,
    archived: bool,
) -> bytes:
    """Write a page of the events route, as `EventsPage` does."""
    events = b",".join(record_json(seq, data) for seq, data in records)
    return b'{"events":[%b],"hasMore":%b,"lastSeq":%d,"archived":%b}' % (
        events,
        to_json(has_more),
        last_seq,
        to_json(archived),
    )


def compact_size(value: JsonValue) -> int:
    """The JSON size of a parsed value, as CONTRACT.md §2.5 counts it."""
    return len(to_json(value))
