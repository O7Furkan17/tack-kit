"""Rebuilds a conversation's rows from its log, to import or restore one."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace

from tack_kit.contract import EventRecord, TurnStatus
from tack_kit.contract.custom import (
    TURN_DEQUEUED,
    TURN_QUEUED,
    TurnDequeuedValue,
    TurnQueuedValue,
)
from tack_kit.contract.events import (
    Custom,
    RunError,
    RunFinished,
    RunStarted,
    TextMessageContent,
    TextMessageStart,
)
from tack_kit.contract.runs import CardSource, IntentSource, RunInfo, TextSource
from tack_kit.log.canonical import answer_meaning, intent_meaning, text_meaning
from tack_kit.log.guard import LogViolationError, apply
from tack_kit.log.kernel import StoredRecord
from tack_kit.log.serialize import event_json
from tack_kit.log.state import CardRow, ConversationState, TurnRow


@dataclass(frozen=True)
class Rebuilt:
    """What a store keeps for a conversation, derived from its log.

    Attributes:
        state: The state after the last record. An open run has an expired
            lease, since no worker holds it.
        records: The records as a store keeps them.
        turns: Every turn the log names, by id.
        cards: Every card, by id.
        open_run_seq: The `seq` of the open run's `RUN_STARTED`, if one is open.
        last_active_at: When the latest user turn was accepted, or `created_at`.
    """

    state: ConversationState
    records: tuple[StoredRecord, ...]
    turns: dict[str, TurnRow]
    cards: dict[str, CardRow]
    open_run_seq: int | None
    last_active_at: int


def _meaning(info: RunInfo, text: str | None) -> str | None:
    # The log keeps no args and no requested duration, so a replay of an
    # imported turn matches a request that named neither.
    match info:
        case TextSource():
            return text_meaning(text or "")
        case IntentSource():
            return intent_meaning(info.intent, None)
        case CardSource():
            return answer_meaning(info.card_id, info.action, None)
        case _:
            return None


def rebuild(
    records: Sequence[EventRecord],
    *,
    caller_id: str,
    created_at: int,
    append_starts: Collection[int] = (),
) -> Rebuilt:
    """Derive a conversation's state, turns and cards from its log.

    Args:
        records: The log, in `seq` order from 1. Records that follow one
            another with one timestamp are read as one append.
        append_starts: The `seq` of each append that starts in the same
            millisecond as the one before it (§2.4), as for `guard.replay`.
        caller_id: The conversation's owner, who sent every user turn.
        created_at: The conversation's `createdAt`.

    Returns:
        The rows.

    Raises:
        LogViolationError: If the log breaks a rule of the guard.
    """
    state = ConversationState(last_ts=created_at)
    cards: dict[str, CardRow] = {}
    turns: dict[str, TurnRow] = {}
    texts: dict[str, str] = {}
    owners: dict[str, str] = {}
    awaiting_text: str | None = None
    run: list[str] = []
    open_seq: int | None = None
    last_active = created_at

    def end(status: TurnStatus) -> None:
        for turn_id in run:
            turns[turn_id] = replace(turns[turn_id], status=status)
        run.clear()

    groups: list[list[EventRecord]] = []
    for position, record in enumerate(records, start=1):
        if record.seq != position:
            raise LogViolationError("seq")
        if (
            groups
            and record.event.timestamp == groups[-1][0].event.timestamp
            and record.seq not in append_starts
        ):
            groups[-1].append(record)
        else:
            groups.append([record])

    for group in groups:
        applied = apply(state, cards, [r.event for r in group], rebuilt=True)
        state = applied.state
        cards.update(applied.cards)
        for record in group:
            event = record.event
            if isinstance(event, RunStarted):
                info = event.metadata.tack_kit
                known = turns.get(event.run_id)
                if known is None:
                    user = info.source != "server"
                    turns[event.run_id] = TurnRow(
                        turn_id=event.run_id,
                        info=info,
                        status="running",
                        caller_id=caller_id if user else None,
                    )
                    if user:
                        last_active = event.timestamp
                else:
                    turns[event.run_id] = replace(known, status="running")
                if info.source == "text" and event.run_id not in texts:
                    awaiting_text = event.run_id
                run[:] = [event.run_id]
                open_seq = record.seq
            elif isinstance(event, TextMessageStart) and event.role == "user":
                if awaiting_text is not None:
                    owners[event.message_id] = awaiting_text
                    awaiting_text = None
            elif isinstance(event, TextMessageContent):
                owner = owners.get(event.message_id)
                if owner is not None:
                    texts[owner] = event.delta
            elif isinstance(event, Custom) and event.name == TURN_QUEUED:
                value = TurnQueuedValue.model_validate(event.value)
                if value.text is not None:
                    texts[value.turn_id] = value.text
                turns[value.turn_id] = TurnRow(
                    turn_id=value.turn_id,
                    info=value.info,
                    status="queued",
                    caller_id=caller_id,
                )
                last_active = event.timestamp
            elif isinstance(event, Custom) and event.name == TURN_DEQUEUED:
                value = TurnDequeuedValue.model_validate(event.value)
                known = turns[value.turn_id]
                if value.reason == "steered":
                    turns[value.turn_id] = replace(known, status="running")
                    run.append(value.turn_id)
                else:
                    turns[value.turn_id] = replace(known, status="cancelled")
            elif isinstance(event, RunFinished):
                end("cancelled" if event.outcome.type == "cancelled" else "succeeded")
                open_seq = None
            elif isinstance(event, RunError):
                end("failed")
                open_seq = None

    for turn_id, row in turns.items():
        text = texts.get(turn_id) if row.info.source == "text" else None
        turns[turn_id] = replace(row, text=text, meaning_hash=_meaning(row.info, text))
    stored = tuple(StoredRecord(seq=r.seq, data=event_json(r.event)) for r in records)
    return Rebuilt(
        state=state,
        records=stored,
        turns=turns,
        cards=cards,
        open_run_seq=open_seq if state.run is not None else None,
        last_active_at=last_active,
    )
