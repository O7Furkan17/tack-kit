"""The conversation so far, read from the log for a handler (internal)."""

from typing import Literal

from tack_kit.contract import EventRecord
from tack_kit.log.serialize import record_json
from tack_kit.store import Store
from tack_kit.turns.handler import HistoryItem

_PAGE = 1_000


async def build_history(
    store: Store, conversation_id: str, max_messages: int
) -> tuple[HistoryItem, ...]:
    """Read the conversation's messages from its log.

    Args:
        store: Where the log is.
        conversation_id: The conversation.
        max_messages: Most messages to return; the latest are kept.

    Returns:
        The messages, oldest first. An answer whose run was cancelled or
        failed is marked interrupted.
    """
    runs: dict[str, bool] = {}
    order: list[str] = []
    messages: dict[str, tuple[Literal["user", "assistant"], str, list[str]]] = {}
    open_run = ""
    after = 0
    while True:
        page = await store.read_log(conversation_id, after=after, limit=_PAGE)
        if page is None:
            return ()
        for stored in page.records:
            event = EventRecord.model_validate_json(
                record_json(stored.seq, stored.data)
            ).event
            match event.type:
                case "RUN_STARTED":
                    open_run = event.run_id
                case "RUN_FINISHED":
                    # §5.3: an unknown outcome counts as succeeded.
                    runs[event.run_id] = event.outcome.type == "cancelled"
                case "RUN_ERROR":
                    # RUN_ERROR names no run; it ends the open one.
                    runs[open_run] = True
                case "TEXT_MESSAGE_START":
                    messages[event.message_id] = (event.role, open_run, [])
                    order.append(event.message_id)
                case "TEXT_MESSAGE_CONTENT":
                    messages[event.message_id][2].append(event.delta)
                case _:
                    pass
        if not page.has_more or not page.records:
            break
        after = page.records[-1].seq
    items = [
        HistoryItem(
            role=role,
            text="".join(parts),
            turn_id=run,
            interrupted=role == "assistant" and runs.get(run, False),
        )
        for role, run, parts in (messages[m] for m in order)
    ]
    return tuple(items[-max_messages:])
