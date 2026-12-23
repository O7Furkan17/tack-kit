"""The frames of the stream route (CONTRACT.md §8.3)."""

from typing import Final

KEEPALIVE: Final = b": keepalive\n\n"
"""The comment the server writes after 15 s with nothing written (§8.5)."""


def retry_block(ms: int) -> bytes:
    """The optional first block, which sets the client's reconnect delay."""
    return b"retry: %d\n\n" % ms


def record_frame(seq: int, event_json: bytes) -> bytes:
    """The frame of one record: its `seq` as the id and its event as data.

    Raises:
        ValueError: If the event bytes hold a line break.
    """
    if b"\n" in event_json or b"\r" in event_json:
        raise ValueError("an event's JSON must be one line")
    return b"id: %d\ndata: %b\n\n" % (seq, event_json)
