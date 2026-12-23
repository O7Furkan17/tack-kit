import uuid

import pytest
from pydantic import TypeAdapter

from tack_kit.clock import ManualClock
from tack_kit.contract.wire import Id
from tack_kit.ids import Uuid7Ids

# CONTRACT.md §2.3.
ID: TypeAdapter[str] = TypeAdapter(Id)


def _timestamp(value: str) -> int:
    return uuid.UUID(value).int >> 80


def test_ids_are_version_7_uuids_that_carry_the_clock_time() -> None:
    clock = ManualClock(1_764_000_000_000)
    ids = Uuid7Ids(clock)

    first = ids()
    clock.advance(5)
    second = ids()

    for value in (first, second):
        parsed = uuid.UUID(value)
        assert (parsed.version, parsed.variant) == (7, uuid.RFC_4122)
        assert value == str(parsed)
        assert ID.validate_python(value) == value
    assert _timestamp(first) == 1_764_000_000_000
    assert _timestamp(second) == 1_764_000_000_005


def test_ids_minted_in_one_millisecond_strictly_increase() -> None:
    # More than the 12-bit counter holds, so it rolls over.
    clock = ManualClock(1_764_000_000_000)
    ids = Uuid7Ids(clock)

    minted = [ids() for _ in range(5_000)]

    assert minted == sorted(minted)
    assert len(set(minted)) == len(minted)
    assert _timestamp(minted[-1]) > clock.now_ms()


def test_a_time_the_id_cannot_hold_is_refused() -> None:
    # A wrapped 48-bit timestamp would sort first.
    with pytest.raises(ValueError, match="range"):
        Uuid7Ids(ManualClock(2**48))()


def test_ids_keep_increasing_when_the_clock_goes_back() -> None:
    clock = ManualClock(1_764_000_000_000)
    ids = Uuid7Ids(clock)
    before = [ids() for _ in range(3)]

    clock.set(1_763_999_999_000)
    after = [ids() for _ in range(3)]

    assert before + after == sorted(before + after)
    assert _timestamp(after[-1]) == 1_764_000_000_000
