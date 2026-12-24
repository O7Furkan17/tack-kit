"""Finding the clean starts of a log (CONTRACT.md §7.6)."""

import json
from bisect import bisect_left
from dataclasses import dataclass, field


@dataclass
class CleanStarts:
    """Follows a log record by record and keeps its run starts and clean starts.

    Attributes:
        runs: The `seq` of every `RUN_STARTED`, ascending.
        clean: The `seq` of every clean start, ascending.
    """

    runs: list[int] = field(default_factory=list[int])
    clean: list[int] = field(default_factory=list[int])
    _cards: set[str] = field(default_factory=set[str])
    _waiting: set[str] = field(default_factory=set[str])

    def add(self, seq: int, data: bytes) -> None:
        """Take the next record of the log.

        Args:
            seq: The record's `seq`.
            data: The record's event as JSON.
        """
        event = json.loads(data)
        kind = event["type"]
        if kind == "RUN_STARTED":
            turn_id = event["runId"]
            self.runs.append(seq)
            # In a valid log no run, message or tool call is open at a run
            # start (§5.1 rule 5, §5.5 rule 17), so only cards and waiting
            # turns can rule one out.
            if not (self._cards or self._waiting - {turn_id}):
                self.clean.append(seq)
            self._waiting.discard(turn_id)
        elif kind == "ACTIVITY_SNAPSHOT":
            if event["content"]["state"] == "open":
                self._cards.add(event["messageId"])
            else:
                self._cards.discard(event["messageId"])
        elif kind == "CUSTOM":
            self._notice(event["name"], event["value"])

    def _notice(self, name: str, value: dict[str, object]) -> None:
        if name == "tack-kit.turn_queued":
            self._waiting.add(str(value["turnId"]))
        elif name == "tack-kit.turn_dequeued":
            self._waiting.discard(str(value["turnId"]))

    def start_for(self, turns: int, before: int) -> int:
        """The `from` of `GET …/tail` (CONTRACT.md §7.6).

        Args:
            turns: How many run starts below `before` to reach back.
            before: Only records with a smaller `seq` count.

        Returns:
            The latest clean start at or before that run start, or 1.
        """
        below = _count_below(self.runs, before)
        if below < turns:
            return 1
        target = self.runs[below - turns]
        reach = _count_below(self.clean, target + 1)
        return self.clean[reach - 1] if reach else 1


def _count_below(seqs: list[int], bound: int) -> int:
    return bisect_left(seqs, bound)
