"""One conversation held in memory and driven through the kernel."""

from collections.abc import Iterable
from dataclasses import replace

from tack_kit.contract import EventRecord
from tack_kit.log.guard import replay
from tack_kit.log.kernel import Accept, Command, Plan, StoredRecord, View, step
from tack_kit.log.serialize import record_json
from tack_kit.log.state import CardRow, ConversationState, TurnRow
from tack_kit.settings import Settings

EPOCH = 1_764_000_000_000
"""The clock reading every conversation here is created at."""

CALLER = "caller-1"
"""Who sends every request, unless a test says otherwise."""


class Conversation:
    """Commits each plan the way a store does, and keeps what was committed."""

    def __init__(self, ids: Iterable[str], settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.state = ConversationState(last_ts=EPOCH)
        self.turns: dict[str, TurnRow] = {}
        self.cards: dict[str, CardRow] = {}
        self.records: list[StoredRecord] = []
        self.append_starts: list[int] = []
        self.last_active_at = EPOCH
        self.now = EPOCH
        self._ids = iter(ids)

    def do(self, cmd: Command, *, after_ms: int = 100, active_turns: int = 0) -> Plan:
        self.now += after_ms
        replayed = None
        if isinstance(cmd, Accept):
            key = cmd.info.client_turn_id
            replayed = next(
                (
                    row
                    for row in self.turns.values()
                    if row.info.source != "server" and row.info.client_turn_id == key
                ),
                None,
            )
            active_turns += sum(
                row.caller_id == cmd.caller_id and row.status in ("queued", "running")
                for row in self.turns.values()
            )
        view = View(
            conversation_id="c1",
            state=self.state,
            turns=dict(self.turns),
            cards=dict(self.cards),
            replayed=replayed,
            active_turns=active_turns,
        )
        plan = step(view, self.now, cmd, lambda: next(self._ids), self.settings)
        if plan.append:
            self.append_starts.append(plan.append[0].seq)
            self.records += plan.append
        self.state = plan.state
        self.turns.update({row.turn_id: row for row in plan.turns})
        for turn_id in plan.forget:
            del self.turns[turn_id]
        self.cards.update({row.card_id: row for row in plan.cards})
        if plan.last_active_at is not None:
            self.last_active_at = plan.last_active_at
        return plan

    def unused_ids(self) -> list[str]:
        return list(self._ids)

    def log(self) -> str:
        return "".join(
            record_json(record.seq, record.data).decode() + "\n"
            for record in self.records
        )

    def events(self, plan: Plan) -> list[str]:
        records = [
            EventRecord.model_validate_json(record_json(record.seq, record.data))
            for record in plan.append
        ]
        return [
            " ".join(
                str(part)
                for part in (
                    record.event.type,
                    getattr(record.event, "code", None),
                    getattr(record.event, "name", None),
                    getattr(getattr(record.event, "outcome", None), "type", None),
                    getattr(record.event, "run_id", None),
                )
                if part is not None
            )
            for record in records
        ]

    def state_from_log(self) -> ConversationState:
        records = [
            EventRecord.model_validate_json(record_json(record.seq, record.data))
            for record in self.records
        ]
        return replay(records, created_at=EPOCH, append_starts=self.append_starts)

    def state_in_log(self) -> ConversationState:
        run = self.state.run
        return replace(
            self.state,
            run=None if run is None else replace(run, lease_expires_ms=0),
            queue=tuple(e for e in self.state.queue if e.source != "server"),
        )
