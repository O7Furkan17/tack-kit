"""Hand-written SSE framing fixtures for stream readers (CONTRACT.md §8.3)."""

import json
from dataclasses import dataclass
from typing import Final

STREAM_SUFFIX: Final = ".json"
"""File suffix of a stream fixture."""

# chr() keeps the invisible character out of this file.
_BOM: Final = chr(0xFEFF)
_NUL: Final = chr(0)

_STARTED: Final = (
    '{"type":"RUN_STARTED","timestamp":1764000000000,"threadId":"c1",'
    '"runId":"t1","metadata":{"tack-kit":{"source":"text","clientTurnId":"k1","maxSeconds":600}}}'
)
_START: Final = (
    '{"type":"TEXT_MESSAGE_START","timestamp":1764000000000,'
    '"messageId":"a1","role":"assistant"}'
)
_DELTA: Final = (
    '{"type":"TEXT_MESSAGE_CONTENT","timestamp":1764000000100,'
    '"messageId":"a1","delta":"Hello"}'
)
_END: Final = '{"type":"TEXT_MESSAGE_END","timestamp":1764000000200,"messageId":"a1"}'


@dataclass(frozen=True)
class Frame:
    """One frame a reader finds; a `seq` of None is a protocol error."""

    data: str
    frame_id: str | None
    seq: int | None


@dataclass(frozen=True)
class StreamFixture:
    """The text of an SSE response, cut into chunks, and the frames it holds."""

    description: str
    chunks: tuple[str, ...]
    frames: tuple[Frame, ...]


def _record(seq: int, data: str) -> Frame:
    return Frame(data=data, frame_id=str(seq), seq=seq)


STREAMS: Final[dict[str, StreamFixture]] = {
    "record-frames": StreamFixture(
        description=(
            "The frames a server writes: an optional retry line, one frame per "
            "record with id and data, and keepalive comments. Lines end with LF."
        ),
        chunks=(
            "retry: 3000\n\n",
            f"id: 41\ndata: {_STARTED}\n\n",
            ": keepalive\n\n",
            f"id: 42\ndata: {_START}\n\nid: 43\ndata: {_DELTA}\n\n",
        ),
        frames=(_record(41, _STARTED), _record(42, _START), _record(43, _DELTA)),
    ),
    "line-endings": StreamFixture(
        description=(
            "CR, LF and CRLF all end a line, also mixed in one frame. A CRLF "
            "cut between two chunks is one line end, and a byte order mark "
            "before the first field is dropped."
        ),
        chunks=(
            f"{_BOM}id: 1\r\ndata: {_START}\r\n\r\n",
            f"id: 2\rdata: {_DELTA}\r\r",
            f"id: 3\ndata: {_DELTA}\r",
            "\n\r",
            f"\nid: 4\r\ndata: {_END}\n\r\n",
        ),
        frames=(
            _record(1, _START),
            _record(2, _DELTA),
            _record(3, _DELTA),
            _record(4, _END),
        ),
    ),
    "split-chunks": StreamFixture(
        description=(
            "Chunks end anywhere: inside a field name, inside the data and "
            "between the two line ends that close a frame. A frame that the "
            "stream cuts off is dropped."
        ),
        chunks=(
            "i",
            "d: 7\nda",
            f"ta: {_DELTA[:30]}",
            f"{_DELTA[30:]}\n",
            "\n",
            f"id: 8\ndata: {_END}\n\nid: 9\ndata: {_END}\n",
        ),
        frames=(_record(7, _DELTA), _record(8, _END)),
    ),
    "field-rules": StreamFixture(
        description=(
            "Fields come in any order. Several data lines are joined with LF. "
            "One space after the colon is dropped, and only one. Comment lines "
            "and unknown fields are ignored, and a block without data is not "
            "a frame."
        ),
        chunks=(
            f"data: {_END}\nid: 5\n\n",
            'id:6\ndata:{"type":"TEXT_MESSAGE_END",\n'
            'data: "timestamp":1764000000200,\n'
            'data:  "messageId":"a1"}\n\n',
            f": a comment\nfuture: field\nid: 7\ndata: {_END}\n: another\n\n",
            "id: 8\n\n",
            f"id: 9\ndata: {_END}\n\n",
        ),
        frames=(
            _record(5, _END),
            _record(
                6,
                '{"type":"TEXT_MESSAGE_END",\n"timestamp":1764000000200,\n'
                ' "messageId":"a1"}',
            ),
            _record(7, _END),
            _record(9, _END),
        ),
    ),
    "frames-that-are-not-records": StreamFixture(
        description=(
            "A frame with an event name other than message is ignored. A frame "
            "without an id, or with an id that is not a seq, is a protocol "
            "error: zero, a leading zero, a sign, a fraction, a word, a number "
            "above 2^53 - 1, or an id with a NUL, which is no id at all. The "
            "id of an earlier frame is never reused. A frame with a usable id "
            "and data that is not JSON keeps its seq."
        ),
        chunks=(
            'event: ping\nid: 1\ndata: {"now":1}\n\n',
            f"event: message\nid: 1\ndata: {_START}\n\n",
            f"data: {_DELTA}\n\n",
            f"id: 0\ndata: {_DELTA}\n\n",
            f"id: 02\ndata: {_DELTA}\n\n",
            f"id: +2\ndata: {_DELTA}\n\n",
            f"id: 2.0\ndata: {_DELTA}\n\n",
            f"id: two\ndata: {_DELTA}\n\n",
            f"id: 9007199254740992\ndata: {_DELTA}\n\n",
            f"id: 2{_NUL}\ndata: {_DELTA}\n\n",
            "id: 2\ndata: not json\n\n",
            f"id: 9007199254740991\ndata: {_END}\n\n",
        ),
        frames=(
            _record(1, _START),
            Frame(data=_DELTA, frame_id=None, seq=None),
            Frame(data=_DELTA, frame_id="0", seq=None),
            Frame(data=_DELTA, frame_id="02", seq=None),
            Frame(data=_DELTA, frame_id="+2", seq=None),
            Frame(data=_DELTA, frame_id="2.0", seq=None),
            Frame(data=_DELTA, frame_id="two", seq=None),
            Frame(data=_DELTA, frame_id="9007199254740992", seq=None),
            Frame(data=_DELTA, frame_id=None, seq=None),
            _record(2, "not json"),
            _record(9007199254740991, _END),
        ),
    ),
    "field-edge-cases": StreamFixture(
        description=(
            "An event line with an empty name means message. A data line "
            "without a colon adds an empty line to the data. Of two id lines "
            "the last one counts, unless it contains a NUL and is ignored. An "
            "id line with an empty value is an id that is not a seq."
        ),
        chunks=(
            f"event:\nid: 1\ndata: {_START}\n\n",
            f"id: 2\ndata\ndata: {_DELTA}\n\n",
            f"id: 9\nid: 3\ndata: {_DELTA}\n\n",
            f"id:\ndata: {_DELTA}\n\n",
            f"id: 4\nid: 7{_NUL}\ndata: {_END}\n\n",
        ),
        frames=(
            _record(1, _START),
            _record(2, "\n" + _DELTA),
            _record(3, _DELTA),
            Frame(data=_DELTA, frame_id="", seq=None),
            _record(4, _END),
        ),
    ),
}
"""Every stream fixture, by file name."""


def render_stream(fixture: StreamFixture) -> str:
    """Render one stream fixture as it is committed."""
    body = {
        "description": fixture.description,
        "chunks": list(fixture.chunks),
        "frames": [
            {
                **({} if frame.frame_id is None else {"id": frame.frame_id}),
                "data": frame.data,
                "seq": frame.seq,
            }
            for frame in fixture.frames
        ],
    }
    return json.dumps(body, indent=2, ensure_ascii=True) + "\n"
