"""Reader fixtures: what a client derives from a log, written out as data.

`valid/<name>.timeline.json` holds timelines of a valid log (CONTRACT.md §5.9);
`tolerance/<name>.json` holds raw records with the outcome of each (§2.6, §5.7).
Expectations are written by hand, so they check a reader instead of echoing one.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

TIMELINE_SUFFIX: Final = ".timeline.json"
"""The file suffix of a valid log's expected timelines."""

TOLERANCE_SUFFIX: Final = ".json"
"""The file suffix of a tolerance fixture."""

Json = Any
"""A JSON value as written to a fixture."""

Result = Literal["applied", "skipped", "duplicate", "gap", "invalid", "unknown"]
"""What a reader does with one record."""


def _with_turn(item: dict[str, Json], turn: str | None) -> dict[str, Json]:
    if turn is not None:
        item["turnId"] = turn
    return item


def _message(
    message_id: str, role: str, text: str, turn: str | None, *, streaming: bool
) -> dict[str, Json]:
    item: dict[str, Json] = {
        "kind": "message",
        "id": message_id,
        "role": role,
        "text": text,
        "state": "streaming" if streaming else "done",
    }
    return _with_turn(item, turn)


def _user(message_id: str, text: str, turn: str | None) -> dict[str, Json]:
    return _message(message_id, "user", text, turn, streaming=False)


def _bot(
    message_id: str, text: str, turn: str | None, *, streaming: bool = False
) -> dict[str, Json]:
    return _message(message_id, "assistant", text, turn, streaming=streaming)


def _tool(
    tool_call_id: str, label: str, turn: str | None, *, running: bool = False
) -> dict[str, Json]:
    item: dict[str, Json] = {
        "kind": "tool",
        "id": tool_call_id,
        "label": label,
        "state": "running" if running else "done",
    }
    return _with_turn(item, turn)


def _card(
    card_id: str,
    kind: str,
    view: Literal["card", "summary", "hidden"],
    content: dict[str, Json],
    turn: str | None,
) -> dict[str, Json]:
    item: dict[str, Json] = {
        "kind": "card",
        "id": card_id,
        "activityType": kind,
        "view": view,
        "content": content,
    }
    return _with_turn(item, turn)


def _chip(turn: str, intent: str, label: str | None = None) -> dict[str, Json]:
    item: dict[str, Json] = {"kind": "intent", "turnId": turn, "intent": intent}
    if label is not None:
        item["label"] = label
    return item


def _error(turn: str, code: str, message: str, *, retryable: bool) -> dict[str, Json]:
    return {
        "kind": "error",
        "turnId": turn,
        "code": code,
        "message": message,
        "retryable": retryable,
    }


def _pending_text(turn: str, text: str) -> dict[str, Json]:
    return {"kind": "pending", "turnId": turn, "source": "text", "text": text}


def _pending_intent(
    turn: str, intent: str, label: str | None = None
) -> dict[str, Json]:
    item: dict[str, Json] = {
        "kind": "pending",
        "turnId": turn,
        "source": "intent",
        "intent": intent,
    }
    if label is not None:
        item["label"] = label
    return item


def _timeline(
    cursor: int,
    items: list[dict[str, Json]],
    turns: dict[str, str],
    *,
    open_run: str | None = None,
    archived: bool = False,
) -> dict[str, Json]:
    timeline: dict[str, Json] = {"items": items, "turns": turns}
    if open_run is not None:
        timeline["openRunId"] = open_run
    timeline["archived"] = archived
    timeline["cursor"] = cursor
    return timeline


def _actions(*actions: tuple[str, str, str]) -> list[Json]:
    return [{"id": i, "label": label, "role": role} for i, label, role in actions]


def _open(actions: list[Json], data: dict[str, Json]) -> dict[str, Json]:
    return {"state": "open", "actions": actions, "data": data}


def _expired(actions: list[Json], data: dict[str, Json]) -> dict[str, Json]:
    return {"state": "expired", "actions": actions, "data": data}


def _answered(
    actions: list[Json], data: dict[str, Json], action: str, summary: str | None
) -> dict[str, Json]:
    content: dict[str, Json] = {
        "state": "answered",
        "actions": actions,
        "data": data,
        "action": action,
    }
    if summary is not None:
        content["summary"] = summary
    return content


_SAVE: Final = _actions(
    ("no", "Not now", "dismiss"), ("yes", "Save summary", "primary")
)
_SAVE_DATA: Final[dict[str, Json]] = {"title": "Save the summary?"}
_DELETE: Final = _actions(
    ("keep", "Keep it", "dismiss"), ("delete", "Delete note", "danger")
)
_DELETE_DATA: Final[dict[str, Json]] = {"note": "Meeting notes, 3 March"}
_DRAFT: Final = _actions(
    ("discard", "Discard", "dismiss"),
    ("edit", "Edit", "secondary"),
    ("send", "Send", "primary"),
)
_FIRST_DRAFT: Final[dict[str, Json]] = {
    "draft": "Thanks for the update. I will review it."
}
_SECOND_DRAFT: Final[dict[str, Json]] = {"draft": "Thanks, will review."}


def _summarized(
    card: dict[str, Json], view: Literal["card", "summary", "hidden"]
) -> list[dict[str, Json]]:
    # The first run of every scenario built on `_summarize_with_card`.
    return [
        _user("u1", "Summarize this page.", "t1"),
        _bot("a1", "The page has three sections: setup, usage and upgrades.", "t1"),
        _card("card1", "confirm", view, card, "t1"),
    ]


Checkpoints = list[tuple[int, dict[str, Json]]]

TIMELINES: dict[str, Callable[[], Checkpoints]] = {}
"""The expected timelines of each valid log, keyed by the log's name."""


def _expect(name: str) -> Callable[[Callable[[], Checkpoints]], None]:
    def register(build: Callable[[], Checkpoints]) -> None:
        TIMELINES[name] = build

    return register


@_expect("text-turn")
def _() -> Checkpoints:
    question = _user("u1", "What does this page cover?", "t1")
    return [
        (
            7,
            _timeline(
                7,
                [
                    question,
                    _bot("a1", "It covers installation, ", "t1", streaming=True),
                ],
                {"t1": "running"},
                open_run="t1",
            ),
        ),
        (
            10,
            _timeline(
                10,
                [
                    question,
                    _bot(
                        "a1",
                        "It covers installation, configuration and upgrades.",
                        "t1",
                    ),
                ],
                {"t1": "succeeded"},
            ),
        ),
    ]


@_expect("tool-call-overlap")
def _() -> Checkpoints:
    question = _user("u1", "Compare the two plans.", "t1")
    return [
        (
            8,
            _timeline(
                8,
                [
                    question,
                    _bot("a1", "Both plans include support. ", "t1", streaming=True),
                    _tool("x1", "Reading the pricing page…", "t1", running=True),
                    _tool("x2", "Searching the help center…", "t1", running=True),
                ],
                {"t1": "running"},
                open_run="t1",
            ),
        ),
        (
            16,
            _timeline(
                16,
                [
                    question,
                    _bot(
                        "a1",
                        "Both plans include support. The basic plan has fewer seats"
                        " and no single sign-on.",
                        "t1",
                    ),
                    _tool("x1", "Reading the pricing page…", "t1"),
                    _tool("x2", "Searching the help center…", "t1"),
                ],
                {"t1": "succeeded"},
            ),
        ),
    ]


@_expect("tool-without-label")
def _() -> Checkpoints:
    return [
        (
            11,
            _timeline(
                11,
                [
                    _user("u1", "When was this page last changed?", "t1"),
                    _tool("x1", "Checking the page history…", "t1"),
                    _bot("a1", "It was last changed on 3 March.", "t1"),
                ],
                {"t1": "succeeded"},
            ),
        )
    ]


@_expect("intent-chip")
def _() -> Checkpoints:
    return [
        (
            13,
            _timeline(
                13,
                [
                    _chip("t1", "summarize_page", "Summarize this page"),
                    _tool("x1", "Reading the page…", "t1"),
                    _bot("a1", "The page has three sections.", "t1"),
                    _chip("t2", "refresh_context"),
                    _bot("a2", "Done. I read the page again.", "t2"),
                ],
                {"t1": "succeeded", "t2": "succeeded"},
            ),
        )
    ]


@_expect("card-open-answered")
def _() -> Checkpoints:
    return [
        (
            9,
            _timeline(
                9, _summarized(_open(_SAVE, _SAVE_DATA), "card"), {"t1": "succeeded"}
            ),
        ),
        (
            15,
            _timeline(
                15,
                [
                    *_summarized(
                        _answered(_SAVE, _SAVE_DATA, "yes", "Summary saved."), "summary"
                    ),
                    _bot("a2", "Saved. You can find it under Notes.", "t2"),
                ],
                {"t1": "succeeded", "t2": "succeeded"},
            ),
        ),
    ]


@_expect("card-dismiss-hidden")
def _() -> Checkpoints:
    return [
        (
            15,
            _timeline(
                15,
                [
                    *_summarized(
                        _answered(_SAVE, _SAVE_DATA, "no", "Not saved."), "hidden"
                    ),
                    _bot("a2", "All right, I did not save it.", "t2"),
                ],
                {"t1": "succeeded", "t2": "succeeded"},
            ),
        )
    ]


@_expect("card-answered-no-summary")
def _() -> Checkpoints:
    return [
        (
            15,
            _timeline(
                15,
                [
                    _user("u1", "Delete my old meeting note.", "t1"),
                    _bot("a1", "Please confirm.", "t1"),
                    _card(
                        "card1",
                        "confirm_delete",
                        "hidden",
                        _answered(_DELETE, _DELETE_DATA, "delete", None),
                        "t1",
                    ),
                    _bot("a2", "The note is deleted.", "t2"),
                ],
                {"t1": "succeeded", "t2": "succeeded"},
            ),
        )
    ]


@_expect("card-expired-by-newer")
def _() -> Checkpoints:
    def items(
        second: dict[str, Json], view: Literal["card", "summary"]
    ) -> list[dict[str, Json]]:
        return [
            _user("u1", "Draft a reply to this thread.", "t1"),
            _bot("a1", "Here is a draft.", "t1"),
            _card(
                "card1", "reply_draft", "hidden", _expired(_DRAFT, _FIRST_DRAFT), "t1"
            ),
            _user("u2", "Make it shorter.", "t2"),
            _bot("a2", "Here is a shorter draft.", "t2"),
            _card("card2", "reply_draft", view, second, "t2"),
        ]

    return [
        (
            19,
            _timeline(
                19,
                items(_open(_DRAFT, _SECOND_DRAFT), "card"),
                {"t1": "succeeded", "t2": "succeeded"},
            ),
        ),
        (
            25,
            _timeline(
                25,
                [
                    *items(
                        _answered(_DRAFT, _SECOND_DRAFT, "send", "Reply sent."),
                        "summary",
                    ),
                    _bot("a3", "Sent.", "t3"),
                ],
                {"t1": "succeeded", "t2": "succeeded", "t3": "succeeded"},
            ),
        ),
    ]


@_expect("card-answer-during-open-message")
def _() -> Checkpoints:
    saved = _summarized(
        _answered(_SAVE, _SAVE_DATA, "yes", "Summary saved."), "summary"
    )
    question = _user("u2", "Also list the open questions.", "t2")
    return [
        (
            17,
            _timeline(
                17,
                # A queued card answer draws no pending item: the card shows it.
                [
                    *saved,
                    question,
                    _bot("a2", "The open questions are ", "t2", streaming=True),
                ],
                {"t1": "succeeded", "t2": "running", "t3": "queued"},
                open_run="t2",
            ),
        ),
        (
            25,
            _timeline(
                25,
                [
                    *saved,
                    question,
                    _bot(
                        "a2", "The open questions are pricing and support hours.", "t2"
                    ),
                    _bot("a3", "I saved the summary.", "t3"),
                ],
                {"t1": "succeeded", "t2": "succeeded", "t3": "succeeded"},
            ),
        ),
    ]


@_expect("card-during-tool-call")
def _() -> Checkpoints:
    request = _user("u1", "Delete my old meeting note.", "t1")
    card = _card("card1", "confirm_delete", "card", _open(_DELETE, _DELETE_DATA), "t1")
    return [
        (
            6,
            _timeline(
                6,
                [request, _tool("x1", "Finding the note…", "t1", running=True), card],
                {"t1": "running"},
                open_run="t1",
            ),
        ),
        (
            12,
            _timeline(
                12,
                [
                    request,
                    _tool("x1", "Finding the note…", "t1"),
                    card,
                    _bot("a1", "Please confirm.", "t1"),
                ],
                {"t1": "succeeded"},
            ),
        ),
    ]


@_expect("queued-two-text-turns-fifo")
def _() -> Checkpoints:
    second = "Also check the second page."
    third = "Then compare them."
    question = _user("u1", "Check the first page.", "t1")
    first_reply = _bot("a1", "The first page lists five steps.", "t1")
    return [
        (
            7,
            _timeline(
                7,
                [
                    question,
                    _tool("x1", "Reading the first page…", "t1", running=True),
                    _pending_text("t2", second),
                    _pending_text("t3", third),
                ],
                {"t1": "running", "t2": "queued", "t3": "queued"},
                open_run="t1",
            ),
        ),
        (
            14,
            _timeline(
                14,
                [
                    question,
                    _tool("x1", "Reading the first page…", "t1"),
                    first_reply,
                    _pending_text("t3", third),
                ],
                {"t1": "succeeded", "t2": "running", "t3": "queued"},
                open_run="t2",
            ),
        ),
        (
            29,
            _timeline(
                29,
                [
                    question,
                    _tool("x1", "Reading the first page…", "t1"),
                    first_reply,
                    _user("u2", second, "t2"),
                    _bot("a2", "The second page lists three steps.", "t2"),
                    _user("u3", third, "t3"),
                    _bot("a3", "The second page leaves out the setup steps.", "t3"),
                ],
                {"t1": "succeeded", "t2": "succeeded", "t3": "succeeded"},
            ),
        ),
    ]


@_expect("queued-then-dequeued")
def _() -> Checkpoints:
    question = _user("u1", "Translate this page into French.", "t1")
    reply = "Voici la traduction. La page explique l'installation."
    return [
        (
            8,
            _timeline(
                8,
                [
                    question,
                    _bot("a1", reply, "t1", streaming=True),
                    _pending_text("t2", "Actually, make it German."),
                ],
                {"t1": "running", "t2": "queued"},
                open_run="t1",
            ),
        ),
        (
            11,
            _timeline(
                11,
                [question, _bot("a1", reply, "t1")],
                {"t1": "succeeded", "t2": "cancelled"},
            ),
        ),
    ]


@_expect("cancel-mid-message")
def _() -> Checkpoints:
    follow_up = "Stop, just give me the title."
    then = "Then the first heading."
    question = _user("u1", "Write a long summary of this page.", "t1")
    stopped = [
        question,
        _bot("a1", "The page starts with ", "t1"),
        _tool("x1", "Reading the page…", "t1"),
    ]
    return [
        (
            8,
            _timeline(
                8,
                [
                    question,
                    _bot("a1", "The page starts with ", "t1", streaming=True),
                    _tool("x1", "Reading the page…", "t1", running=True),
                    _pending_text("t2", follow_up),
                ],
                {"t1": "running", "t2": "queued"},
                open_run="t1",
            ),
        ),
        (
            12,
            _timeline(
                12,
                [*stopped, _pending_text("t2", follow_up)],
                {"t1": "cancelled", "t2": "queued"},
            ),
        ),
        (
            29,
            _timeline(
                29,
                [
                    *stopped,
                    _user("u2", follow_up, "t2"),
                    _bot("a2", "The title is “Getting started”.", "t2"),
                    _user("u3", then, "t3"),
                    _bot("a3", "The first heading is “Install”.", "t3"),
                ],
                {"t1": "cancelled", "t2": "succeeded", "t3": "succeeded"},
            ),
        ),
    ]


@_expect("paused-queue-remove-and-send-now")
def _() -> Checkpoints:
    question = _user("u1", "Summarize this page.", "t1")
    stopped = [question, _bot("a1", "This page ", "t1")]
    return [
        (
            11,
            _timeline(
                11,
                [
                    *stopped,
                    _pending_text("t2", "Shorter, please."),
                    _pending_text("t3", "And in French."),
                    _pending_text("t4", "Add a title."),
                ],
                {"t1": "cancelled", "t2": "queued", "t3": "queued", "t4": "queued"},
            ),
        ),
        (
            14,
            _timeline(
                14,
                [
                    *stopped,
                    _pending_text("t2", "Shorter, please."),
                    _pending_text("t3", "And in French."),
                ],
                {
                    "t1": "cancelled",
                    "t2": "queued",
                    "t3": "queued",
                    "t4": "cancelled",
                    "s1": "succeeded",
                },
            ),
        ),
        (
            26,
            _timeline(
                26,
                [
                    *stopped,
                    _user("u2", "Shorter, please.", "t2"),
                    _user("u3", "And in French.", "t3"),
                    _bot("a2", "Une page courte.", "t2"),
                ],
                {
                    "t1": "cancelled",
                    "t2": "succeeded",
                    "t3": "succeeded",
                    "t4": "cancelled",
                    "s1": "succeeded",
                },
            ),
        ),
    ]


@_expect("archive-while-paused")
def _() -> Checkpoints:
    return [
        (
            12,
            _timeline(
                12,
                [
                    _user("u1", "Summarize this page.", "t1"),
                    _bot("a1", "", "t1"),
                ],
                {"t1": "cancelled", "t2": "cancelled", "s1": "succeeded"},
                archived=True,
            ),
        )
    ]


@_expect("archive-while-busy")
def _() -> Checkpoints:
    saved = _summarized(
        _answered(_SAVE, _SAVE_DATA, "yes", "Summary saved."), "summary"
    )
    question = _user("u2", "Now list the action items.", "t2")
    return [
        (
            19,
            _timeline(
                19,
                [
                    *saved,
                    question,
                    _bot("a2", "The action items are ", "t2", streaming=True),
                    _tool("x1", "Searching the page…", "t2", running=True),
                    _pending_text("t3", "And who owns them?"),
                ],
                {"t1": "succeeded", "t2": "running", "t3": "queued", "t4": "queued"},
                open_run="t2",
            ),
        ),
        (
            26,
            _timeline(
                26,
                [
                    *saved,
                    question,
                    _bot("a2", "The action items are ", "t2"),
                    _tool("x1", "Searching the page…", "t2"),
                ],
                {
                    "t1": "succeeded",
                    "t2": "cancelled",
                    "t3": "cancelled",
                    "t4": "cancelled",
                },
                archived=True,
            ),
        ),
    ]


@_expect("archive-while-idle")
def _() -> Checkpoints:
    return [
        (
            11,
            _timeline(
                11,
                [
                    _user("u1", "Hello!", "t1"),
                    _bot("a1", "Hello! How can I help?", "t1"),
                ],
                {"t1": "succeeded", "t2": "succeeded"},
                archived=True,
            ),
        )
    ]


@_expect("run-error-turn-lost")
def _() -> Checkpoints:
    question = _user("u1", "Explain the setup steps.", "t1")
    return [
        (
            7,
            _timeline(
                7,
                [
                    question,
                    _bot("a1", "First, install ", "t1", streaming=True),
                    _pending_intent("t2", "summarize_page", "Summarize this page"),
                ],
                {"t1": "running", "t2": "queued"},
                open_run="t1",
            ),
        ),
        (
            14,
            _timeline(
                14,
                [
                    question,
                    _bot("a1", "First, install ", "t1"),
                    _error(
                        "t1",
                        "turn_lost",
                        "The reply stopped unexpectedly. Please try again.",
                        retryable=True,
                    ),
                    _chip("t2", "summarize_page", "Summarize this page"),
                    _bot("a2", "The page has three sections.", "t2"),
                ],
                {"t1": "failed", "t2": "succeeded"},
            ),
        ),
    ]


@_expect("turn-timeout")
def _() -> Checkpoints:
    return [
        (
            11,
            _timeline(
                11,
                [
                    _user("u1", "Find every mention of pricing.", "t1"),
                    _tool("x1", "Searching the site…", "t1"),
                    _tool("x2", "Searching the help center…", "t1"),
                    _error(
                        "t1",
                        "turn_timeout",
                        "This took too long. Please try again.",
                        retryable=True,
                    ),
                ],
                {"t1": "failed"},
            ),
        )
    ]


@_expect("turn-durations")
def _() -> Checkpoints:
    question = _user("u1", "Is the status page up?", "t1")
    timeout = _error(
        "t1", "turn_timeout", "This took too long. Please try again.", retryable=True
    )
    return [
        (
            6,
            _timeline(
                6,
                [question, timeout, _chip("t2", "deep_search", "Search in depth")],
                {"t1": "failed", "t2": "running"},
                open_run="t2",
            ),
        ),
        (
            10,
            _timeline(
                10,
                [
                    question,
                    timeout,
                    _chip("t2", "deep_search", "Search in depth"),
                    _bot("a1", "I found three reports on the outage.", "t2"),
                ],
                {"t1": "failed", "t2": "succeeded"},
            ),
        ),
    ]


@_expect("timeout-starts-queued")
def _() -> Checkpoints:
    question = _user("u1", "Check every page for broken links.", "t1")
    follow_up = "Only the first page, please."
    return [
        (
            7,
            _timeline(
                7,
                [
                    question,
                    _bot("a1", "Checking ", "t1", streaming=True),
                    _pending_text("t2", follow_up),
                ],
                {"t1": "running", "t2": "queued"},
                open_run="t1",
            ),
        ),
        (
            17,
            _timeline(
                17,
                [
                    question,
                    _bot("a1", "Checking ", "t1"),
                    _error(
                        "t1",
                        "turn_timeout",
                        "This took too long. Please try again.",
                        retryable=True,
                    ),
                    _user("u2", follow_up, "t2"),
                    _bot("a2", "The first page has no broken links.", "t2"),
                ],
                {"t1": "failed", "t2": "succeeded"},
            ),
        ),
    ]


@_expect("turn-failed")
def _() -> Checkpoints:
    return [
        (
            8,
            _timeline(
                8,
                [
                    _user("u1", "Summarize this page.", "t1"),
                    _bot("a1", "The page ", "t1"),
                    _error(
                        "t1",
                        "turn_failed",
                        "Something went wrong. Please try again.",
                        retryable=True,
                    ),
                ],
                {"t1": "failed"},
            ),
        )
    ]


@_expect("cancel-queued-during-recovery")
def _() -> Checkpoints:
    question = _user("u1", "Summarize the release notes.", "t1")
    lost = _error(
        "t1",
        "turn_lost",
        "The reply stopped unexpectedly. Please try again.",
        retryable=True,
    )
    return [
        (
            8,
            _timeline(
                8,
                [
                    question,
                    _bot("a1", "The release ", "t1", streaming=True),
                    _pending_text("t2", "Skip the fixes."),
                    _pending_intent("t3", "refresh_context"),
                ],
                {"t1": "running", "t2": "queued", "t3": "queued"},
                open_run="t1",
            ),
        ),
        (
            12,
            _timeline(
                12,
                [
                    question,
                    _bot("a1", "The release ", "t1"),
                    lost,
                    _chip("t3", "refresh_context"),
                ],
                {"t1": "failed", "t2": "cancelled", "t3": "running"},
                open_run="t3",
            ),
        ),
        (
            16,
            _timeline(
                16,
                [
                    question,
                    _bot("a1", "The release ", "t1"),
                    lost,
                    _chip("t3", "refresh_context"),
                    _bot("a3", "Done. I read the page again.", "t3"),
                ],
                {"t1": "failed", "t2": "cancelled", "t3": "succeeded"},
            ),
        ),
    ]


@_expect("server-run-custom")
def _() -> Checkpoints:
    return [
        (
            11,
            _timeline(
                11,
                [
                    _user("u1", "What changed since yesterday?", "t1"),
                    _bot("a1", "Two pages changed. I am preparing a report.", "t1"),
                ],
                {"t1": "succeeded", "t2": "succeeded"},
            ),
        )
    ]


@_expect("server-run-held-behind-user-turns")
def _() -> Checkpoints:
    done = [
        _user("u1", "Summarize the changes.", "t1"),
        _bot("a1", "Three pages changed.", "t1"),
        _user("u2", "And list the authors.", "t2"),
        _bot("a2", "Ana and Ben wrote them.", "t2"),
    ]
    return [
        (
            19,
            _timeline(
                19,
                [*done, _pending_intent("t3", "refresh_context")],
                {
                    "t1": "succeeded",
                    "t2": "succeeded",
                    "t3": "queued",
                    "s1": "running",
                },
                open_run="s1",
            ),
        ),
        (
            26,
            _timeline(
                26,
                [
                    *done,
                    _chip("t3", "refresh_context"),
                    _bot("a3", "Done. I read the page again.", "t3"),
                ],
                {
                    "t1": "succeeded",
                    "t2": "succeeded",
                    "t3": "succeeded",
                    "s1": "succeeded",
                },
            ),
        ),
    ]


@_expect("archive-running-server-run")
def _() -> Checkpoints:
    first = [
        _user("u1", "Any news?", "t1"),
        _bot("a1", "Not yet. I will check the feeds.", "t1"),
    ]
    return [
        (
            11,
            _timeline(
                11,
                [*first, _pending_text("t2", "Show me the news.")],
                {"t1": "succeeded", "s1": "running", "t2": "queued"},
                open_run="s1",
            ),
        ),
        (
            14,
            _timeline(
                14,
                first,
                {"t1": "succeeded", "s1": "cancelled", "t2": "cancelled"},
                archived=True,
            ),
        ),
    ]


@_expect("steer-mid-run")
def _() -> Checkpoints:
    bullets, short = "Use bullet points.", "And keep it short."
    question = _user("u1", "Draft the release note.", "t1")
    tool = _tool("x1", "Reading the changes", "t1")
    steered = [_user("u2", bullets, "t2"), _user("u3", short, "t3")]
    waiting = _pending_intent("t4", "refresh_context")
    return [
        (
            10,
            _timeline(
                10,
                [
                    question,
                    tool,
                    _pending_text("t2", bullets),
                    _pending_text("t3", short),
                    waiting,
                ],
                {"t1": "running", "t2": "queued", "t3": "queued", "t4": "queued"},
                open_run="t1",
            ),
        ),
        (
            18,
            _timeline(
                18,
                [question, tool, *steered, waiting],
                {"t1": "running", "t2": "running", "t3": "running", "t4": "queued"},
                open_run="t1",
            ),
        ),
        (
            27,
            _timeline(
                27,
                [
                    question,
                    tool,
                    *steered,
                    _bot("a1", "- Three fixes.\n- One new setting.", "t1"),
                    _chip("t4", "refresh_context"),
                    _bot("a2", "Done. I read the page again.", "t4"),
                ],
                {
                    "t1": "succeeded",
                    "t2": "succeeded",
                    "t3": "succeeded",
                    "t4": "succeeded",
                },
            ),
        ),
    ]


@_expect("steer-into-server-run")
def _() -> Checkpoints:
    ask = "Only the security fixes, please."
    first = [
        _user("u1", "Send me the weekly digest.", "t1"),
        _bot("a1", "I will write it in a moment.", "t1"),
    ]
    return [
        (
            11,
            _timeline(
                11,
                [*first, _pending_text("t2", ask)],
                {"t1": "succeeded", "s1": "running", "t2": "queued"},
                open_run="s1",
            ),
        ),
        (
            15,
            _timeline(
                15,
                [*first, _user("u2", ask, "t2")],
                {"t1": "succeeded", "s1": "running", "t2": "running"},
                open_run="s1",
            ),
        ),
        (
            19,
            _timeline(
                19,
                [
                    *first,
                    _user("u2", ask, "t2"),
                    _bot("a2", "Two security fixes shipped this week.", "s1"),
                ],
                {"t1": "succeeded", "s1": "succeeded", "t2": "succeeded"},
            ),
        ),
    ]


@_expect("steered-run-cancelled")
def _() -> Checkpoints:
    question = _user("u1", "Summarize the budget.", "t1")
    first = _bot("a1", "The budget grew by four percent.", "t1")
    ask = _user("u2", "Compare it with last year.", "t2")
    return [
        (
            13,
            _timeline(
                13,
                [question, first, ask],
                {"t1": "running", "t2": "running"},
                open_run="t1",
            ),
        ),
        (
            17,
            _timeline(
                17,
                [question, first, ask, _bot("a2", "Last year it ", "t1")],
                {"t1": "cancelled", "t2": "cancelled"},
            ),
        ),
    ]


@_expect("send-now-sends-the-queue-together")
def _() -> Checkpoints:
    unpaid, total = "Also list the unpaid ones.", "And give me the total."
    later = "Then export them."
    question = _user("u1", "Summarise the March invoices.", "t1")
    behind = [_pending_intent("t4", "refresh_context"), _pending_text("t5", later)]
    joined = [_user("u2", unpaid, "t2"), _user("u3", total, "t3")]
    return [
        (
            11,
            _timeline(
                11,
                [
                    question,
                    _bot("a1", "March had 14 invoices. ", "t1", streaming=True),
                    _pending_text("t2", unpaid),
                    _pending_text("t3", total),
                    *behind,
                ],
                {
                    "t1": "running",
                    "t2": "queued",
                    "t3": "queued",
                    "t4": "queued",
                    "t5": "queued",
                },
                open_run="t1",
            ),
        ),
        (
            21,
            _timeline(
                21,
                [
                    question,
                    _bot("a1", "March had 14 invoices. ", "t1"),
                    *joined,
                    *behind,
                ],
                {
                    "t1": "cancelled",
                    "t2": "running",
                    "t3": "running",
                    "t4": "queued",
                    "t5": "queued",
                },
                open_run="t2",
            ),
        ),
        (
            38,
            _timeline(
                38,
                [
                    question,
                    _bot("a1", "March had 14 invoices. ", "t1"),
                    *joined,
                    _bot(
                        "a2", "Two are unpaid: 7 and 12. The total is 4 120 EUR.", "t2"
                    ),
                    _chip("t4", "refresh_context"),
                    _bot("a4", "Done. I read the page again.", "t4"),
                    _user("u5", later, "t5"),
                    _bot("a5", "Exported to invoices-march.csv.", "t5"),
                ],
                {
                    "t1": "cancelled",
                    "t2": "succeeded",
                    "t3": "succeeded",
                    "t4": "succeeded",
                    "t5": "succeeded",
                },
            ),
        ),
    ]


@_expect("send-now-into-a-steering-run")
def _() -> Checkpoints:
    late, short = "Mention the late delivery.", "Keep it short."
    question = _user("u1", "Draft a reply to the supplier.", "t1")
    return [
        (
            9,
            _timeline(
                9,
                [
                    question,
                    _bot("a1", "Dear supplier, thank you for ", "t1", streaming=True),
                    _pending_text("t2", late),
                    _pending_text("t3", short),
                ],
                {"t1": "running", "t2": "queued", "t3": "queued"},
                open_run="t1",
            ),
        ),
        (
            22,
            _timeline(
                22,
                [
                    question,
                    _bot("a1", "Dear supplier, thank you for ", "t1"),
                    _user("u2", late, "t2"),
                    _user("u3", short, "t3"),
                    _bot(
                        "a2",
                        "Dear supplier, the order arrived late. Please confirm.",
                        "t1",
                    ),
                ],
                {"t1": "succeeded", "t2": "succeeded", "t3": "succeeded"},
            ),
        ),
    ]


@_expect("send-now-behind-a-server-run")
def _() -> Checkpoints:
    which, why = "Which invoices changed?", "And why?"
    return [
        (
            7,
            _timeline(
                7,
                [_pending_text("t2", which), _pending_text("t4", why)],
                {"s1": "running", "t2": "queued", "t3": "cancelled", "t4": "queued"},
                open_run="s1",
            ),
        ),
        (
            20,
            _timeline(
                20,
                [
                    _user("u2", which, "t2"),
                    _user("u4", why, "t4"),
                    _bot("a2", "Invoices 7 and 12 changed: both were paid.", "t2"),
                ],
                {
                    "s1": "succeeded",
                    "t2": "succeeded",
                    "t3": "cancelled",
                    "t4": "succeeded",
                },
            ),
        ),
    ]


@_expect("send-now-ahead-of-server-run")
def _() -> Checkpoints:
    ask = "Stop, just give me the total."
    question = _user("u1", "List every invoice of March.", "t1")
    return [
        (
            7,
            _timeline(
                7,
                [
                    question,
                    _bot("a1", "Invoice 1: ", "t1", streaming=True),
                    _pending_text("t2", ask),
                ],
                {"t1": "running", "t2": "queued"},
                open_run="t1",
            ),
        ),
        (
            21,
            _timeline(
                21,
                [
                    question,
                    _bot("a1", "Invoice 1: ", "t1"),
                    _user("u2", ask, "t2"),
                    _bot("a2", "The total is 4 120 EUR.", "t2"),
                ],
                {"t1": "cancelled", "t2": "succeeded", "s1": "succeeded"},
            ),
        ),
    ]


_TIME: Final = 1_764_000_000_000


def _event(event_type: str, **fields: Json) -> dict[str, Json]:
    return {"type": event_type, "timestamp": _TIME, **fields}


def _run_started(turn: str, info: dict[str, Json]) -> dict[str, Json]:
    return _event("RUN_STARTED", threadId="c1", runId=turn, metadata={"tack-kit": info})


def _text_info(client_turn_id: str) -> dict[str, Json]:
    return {"source": "text", "clientTurnId": client_turn_id, "maxSeconds": 600}


def _run_finished(turn: str, outcome: str = "success") -> dict[str, Json]:
    return _event("RUN_FINISHED", threadId="c1", runId=turn, outcome={"type": outcome})


def _run_error(
    code: str, message: str, retryable: bool | None = None
) -> dict[str, Json]:
    if retryable is None:
        return _event("RUN_ERROR", code=code, message=message)
    return _event(
        "RUN_ERROR",
        code=code,
        message=message,
        metadata={"tack-kit": {"retryable": retryable}},
    )


def _start(message_id: str, role: str = "assistant") -> dict[str, Json]:
    return _event("TEXT_MESSAGE_START", messageId=message_id, role=role)


def _delta(message_id: str, delta: Json) -> dict[str, Json]:
    return _event("TEXT_MESSAGE_CONTENT", messageId=message_id, delta=delta)


def _end(message_id: str) -> dict[str, Json]:
    return _event("TEXT_MESSAGE_END", messageId=message_id)


def _tool_start(tool_call_id: str, label: str) -> dict[str, Json]:
    return _event("TOOL_CALL_START", toolCallId=tool_call_id, toolCallName=label)


def _tool_end(tool_call_id: str) -> dict[str, Json]:
    return _event("TOOL_CALL_END", toolCallId=tool_call_id)


def _tool_result(result_id: str, tool_call_id: str) -> dict[str, Json]:
    return _event(
        "TOOL_CALL_RESULT", messageId=result_id, toolCallId=tool_call_id, content=""
    )


def _snapshot(card_id: str, kind: str, content: Json) -> dict[str, Json]:
    return _event(
        "ACTIVITY_SNAPSHOT", messageId=card_id, activityType=kind, content=content
    )


def _custom(name: str, value: Json) -> dict[str, Json]:
    return _event("CUSTOM", name=name, value=value)


def _queued(
    turn: str, info: dict[str, Json], text: str | None = None
) -> dict[str, Json]:
    value: dict[str, Json] = {"turnId": turn, "info": info}
    if text is not None:
        value["text"] = text
    return _custom("tack-kit.turn_queued", value)


def _dequeued(turn: str, reason: str) -> dict[str, Json]:
    return _custom("tack-kit.turn_dequeued", {"turnId": turn, "reason": reason})


def _sent_now(turn: str) -> dict[str, Json]:
    return _custom("tack-kit.turn_sent_now", {"turnId": turn})


def _steered(turn: str, message_id: str) -> dict[str, Json]:
    value = {"turnId": turn, "reason": "steered", "messageId": message_id}
    return _custom("tack-kit.turn_dequeued", value)


@dataclass(frozen=True)
class Outcome:
    """What a reader does with one record.

    Attributes:
        reported: Whether the reader reports `invalid_event`.
        app: Whether the app's event callback receives the event.
    """

    result: Result
    reported: bool = False
    app: bool = False


APPLIED: Final = Outcome("applied")
SKIPPED: Final = Outcome("skipped", reported=True)
INVALID: Final = Outcome("invalid", reported=True)


@dataclass(frozen=True)
class Tolerance:
    """One tolerance fixture."""

    description: str
    steps: list[tuple[Json, Outcome]]
    timeline: dict[str, Json]


TOLERANCE: dict[str, Callable[[], Tolerance]] = {}
"""The tolerance fixtures, keyed by name."""


def _tolerance(name: str) -> Callable[[Callable[[], Tolerance]], None]:
    def register(build: Callable[[], Tolerance]) -> None:
        TOLERANCE[name] = build

    return register


class _Steps:
    def __init__(self) -> None:
        self.steps: list[tuple[Json, Outcome]] = []
        self._next = 1

    def add(self, event: Json, outcome: Outcome = APPLIED) -> None:
        self.at(self._next, event, outcome)

    def at(self, seq: int, event: Json, outcome: Outcome) -> None:
        self.record({"seq": seq, "event": event}, outcome)

    def record(self, record: Json, outcome: Outcome) -> None:
        self.steps.append((record, outcome))
        # Only a record taken at cursor + 1 moves the cursor.
        if outcome.result in ("duplicate", "gap") or not isinstance(record, dict):
            return
        seq: object = cast("dict[str, object]", record).get("seq")
        if type(seq) is int and seq == self._next:
            self._next = seq + 1


@_tolerance("lenient-values")
def _() -> Tolerance:
    long_id = "m" * 200
    ok = _actions(("ok", "OK", "primary"))
    s = _Steps()
    start = _run_started("t1", {**_text_info("k1"), "future": 1})
    start["extra"] = True
    start["metadata"]["acme"] = {"trace": "abc"}
    s.record({"seq": 1, "event": start, "receivedAt": 5}, APPLIED)
    s.add(_start("u1", "user"))
    s.add(_delta("u1", "Hi"))
    s.add(_end("u1"))
    s.add(_start(long_id))
    s.add(_delta(long_id, ""))
    s.add(_delta(long_id, "Hello"))
    s.add(_end(long_id))
    card = _open(_actions(("ok", "OK", "primary")), {})
    card["actions"][0]["icon"] = "check"
    card["extraContent"] = 1
    s.add(_snapshot("card1", "Confirm Kind!", card))
    s.add({**_tool_start("x1", "Looking…"), "parentMessageId": None})
    s.add(_tool_end("x1"))
    s.add(_tool_result("r1", "x1"))
    s.add(
        _snapshot(
            "card1", "Confirm Kind!", {**_answered(ok, {}, "ok", None), "summary": 5}
        )
    )
    s.add(_run_finished("t1"))
    return Tolerance(
        "Unknown fields anywhere are dropped, unknown metadata keys are kept, and"
        " values that break a pattern or a length (a 200-character id, an empty"
        " delta, a card kind with capitals) are applied: readers check only"
        " presence, JSON types and closed sets. An optional field with the wrong"
        " JSON type (a null parentMessageId, a numeric summary) is treated as"
        " absent (§2.6).",
        s.steps,
        _timeline(
            14,
            [
                _user("u1", "Hi", "t1"),
                _bot(long_id, "Hello", "t1"),
                _card(
                    "card1",
                    "Confirm Kind!",
                    "hidden",
                    _answered(ok, {}, "ok", None),
                    "t1",
                ),
                _tool("x1", "Looking…", "t1"),
            ],
            {"t1": "succeeded"},
        ),
    )


@_tolerance("optional-run-duration")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", {"source": "text", "clientTurnId": "k1"}))
    s.add(_start("u1", "user"))
    s.add(_delta("u1", "Hi"))
    s.add(_end("u1"))
    s.add(_run_finished("t1"))
    ping = {"source": "intent", "clientTurnId": "k2", "intent": "ping"}
    s.add(_run_started("t2", {**ping, "maxSeconds": "600"}))
    later = {"source": "text", "clientTurnId": "k3"}
    s.add(_queued("t3", later, "Later."))
    s.add(_run_finished("t2"))
    s.add(_run_started("t3", later))
    s.add(_start("u3", "user"))
    s.add(_delta("u3", "Later."))
    s.add(_end("u3"))
    last = {"source": "text", "clientTurnId": "k4"}
    s.add(_queued("t4", {**last, "maxSeconds": 1.5}, "Last."))
    s.add(_run_finished("t3"))
    s.add(_run_started("t4", {**last, "maxSeconds": 600}))
    s.add(_start("u4", "user"))
    s.add(_delta("u4", "Last."))
    s.add(_end("u4"))
    s.add(_run_finished("t4"))
    return Tolerance(
        "A reader treats maxSeconds as optional (§4.1): a RUN_STARTED or a"
        " turn_queued whose RunInfo lacks it, or holds a value that is not an"
        " integer, is applied like any other and its turn shows.",
        s.steps,
        _timeline(
            19,
            [
                _user("u1", "Hi", "t1"),
                _chip("t2", "ping"),
                _user("u3", "Later.", "t3"),
                _user("u4", "Last.", "t4"),
            ],
            {
                "t1": "succeeded",
                "t2": "succeeded",
                "t3": "succeeded",
                "t4": "succeeded",
            },
        ),
    )


@_tolerance("unknown-types-and-customs")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_event("REASONING_START", messageId="rs1"), Outcome("unknown", app=True))
    s.add(
        _event("STATE_DELTA", delta=[{"op": "add", "path": "/a", "value": 1}]),
        Outcome("unknown", app=True),
    )
    s.add(_custom("tack-kit.future", {"a": 1}), Outcome("applied", app=True))
    s.add(_custom("acme.cart_updated", {"items": 2}), Outcome("applied", app=True))
    s.add(_start("a1"))
    s.add(_delta("a1", "Done."))
    s.add(_end("a1"))
    s.add(_run_finished("t1"))
    return Tolerance(
        "Unknown event types advance the cursor, draw nothing and reach the app;"
        " so do CUSTOM events with an unknown tack-kit name or an app name (§1.4).",
        s.steps,
        _timeline(9, [_bot("a1", "Done.", "t1")], {"t1": "succeeded"}),
    )


@_tolerance("open-set-fallbacks")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", {"source": "scheduled", "clientTurnId": "k1"}))
    s.add(_snapshot("card1", "confirm", _open(_actions(("go", "Go", "warning")), {})))
    s.add(
        _snapshot(
            "card2",
            "review",
            {
                "state": "pending_review",
                "actions": _actions(("ok", "OK", "primary")),
                "data": {},
            },
        )
    )
    s.add(_snapshot("card3", "poll", _open(_actions(("yes", "Yes", "primary")), {})))
    s.add(
        _snapshot(
            "card3",
            "poll",
            {
                "state": "pending_review",
                "actions": _actions(("yes", "Yes", "primary")),
                "data": {},
            },
        )
    )
    s.add(_queued("t2", {"source": "scheduled"}))
    s.add(_queued("t3", _text_info("k3"), "Later."))
    s.add(_dequeued("t3", "superseded"))
    s.add(_run_finished("t1", "interrupt"))
    s.add(_run_started("t2", {"source": "scheduled"}))
    s.add(_run_finished("t2"))
    return Tolerance(
        "Open-set fallbacks (§1.4): an unknown run source draws no chip or pending"
        " item, an unknown action role becomes secondary, a card in an unknown"
        " state, its first or a later one, is kept hidden with only its state, an"
        " unknown dequeue reason means cancelled, and an unknown outcome means"
        " succeeded.",
        s.steps,
        _timeline(
            11,
            [
                _card(
                    "card1",
                    "confirm",
                    "card",
                    _open(_actions(("go", "Go", "secondary")), {}),
                    "t1",
                ),
                _card("card2", "review", "hidden", {"state": "pending_review"}, "t1"),
                _card("card3", "poll", "hidden", {"state": "pending_review"}, "t1"),
            ],
            {"t1": "succeeded", "t2": "succeeded", "t3": "cancelled"},
        ),
    )


@_tolerance("malformed-known-events")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_event("TEXT_MESSAGE_CONTENT", messageId="a1"), INVALID)
    s.add(_delta("a1", 42), INVALID)
    s.add(_start("m2", "system"), INVALID)
    s.add(_event("TOOL_CALL_START", toolCallId="x1"), INVALID)
    s.add(
        _custom("tack-kit.turn_queued", {"info": _text_info("k2"), "text": "x"}),
        INVALID,
    )
    s.add(_queued("t2", _text_info("k2")), INVALID)
    s.add(_queued("t3", {"source": "server"}), INVALID)
    s.add(_snapshot("card1", "confirm", "open"), INVALID)
    s.add(_event("RUN_ERROR", message="No code."), INVALID)
    s.add(
        _event(
            "RUN_ERROR",
            code="turn_failed",
            message="Bad flag.",
            metadata={"tack-kit": {"retryable": "yes"}},
        ),
        INVALID,
    )
    s.add(_delta("a1", "ok"))
    s.add(_end("a1"))
    s.add({**_run_finished("t1"), "timestamp": "now"}, INVALID)
    s.add(_run_finished("t1"))
    return Tolerance(
        "A known event with a missing field, a wrong JSON type, an unknown"
        " closed-set value or a library CUSTOM value of the wrong shape is"
        " invalid: skipped and reported, while the cursor advances and the stream"
        " goes on (§2.6).",
        s.steps,
        _timeline(16, [_bot("a1", "ok", "t1")], {"t1": "succeeded"}),
    )


@_tolerance("malformed-records")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    stray = _start("zz")
    no_seq = Outcome("invalid", reported=True)
    s.record("garbage", no_seq)
    s.record({"event": stray}, no_seq)
    s.record({"seq": 0, "event": stray}, no_seq)
    s.record({"seq": 2.5, "event": stray}, no_seq)
    s.record({"seq": "2", "event": stray}, no_seq)
    s.record({"seq": 9_007_199_254_740_992, "event": stray}, no_seq)
    s.at(2, "TEXT_MESSAGE_START", INVALID)
    s.at(3, {"type": 42}, INVALID)
    s.add(_start("a1"))
    s.add(_delta("a1", "Fine."))
    s.add(_end("a1"))
    s.add(_run_finished("t1"))
    return Tolerance(
        "A record that is not an object or has no usable seq is invalid and"
        " leaves the cursor in place; a record with a usable seq but an event"
        " that is not an object with a string type is invalid and advances the"
        " cursor (§2.6).",
        s.steps,
        _timeline(7, [_bot("a1", "Fine.", "t1")], {"t1": "succeeded"}),
    )


@_tolerance("duplicates-and-gaps")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.at(2, _start("a1"), Outcome("duplicate"))
    s.at(1, _run_started("t1", _text_info("k1")), Outcome("duplicate"))
    s.at(3, _delta("a1", "One "), APPLIED)
    s.at(5, _delta("a1", "Three"), Outcome("gap"))
    s.at(4, _delta("a1", "Two "), APPLIED)
    s.at(5, _delta("a1", "Three"), APPLIED)
    s.add(_end("a1"))
    s.add(_run_finished("t1"))
    return Tolerance(
        "A record at or below the cursor is a duplicate and is dropped; a record"
        " past cursor + 1 is a gap and is not applied until the records between"
        " arrive (§8.6). Neither is reported.",
        s.steps,
        _timeline(7, [_bot("a1", "One Two Three", "t1")], {"t1": "succeeded"}),
    )


@_tolerance("no-open-run")
def _() -> Tolerance:
    s = _Steps()
    s.add(_start("a0"))
    s.add(_delta("a0", "Welcome."))
    s.add(_end("a0"))
    s.add(_run_finished("t9"), SKIPPED)
    s.add(_run_error("turn_failed", "Nothing was running."), SKIPPED)
    s.add(_start("o1"))
    s.add(_delta("o1", "Stray"))
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("u1", "user"))
    s.add(_delta("u1", "Hi"))
    s.add(_end("u1"))
    s.add(_run_finished("t1"))
    s.add(_run_error("turn_failed", "Too late."), SKIPPED)
    return Tolerance(
        "Events while no run is open are applied without a turn and not"
        " reported, and the next RUN_STARTED closes an item they left open, so"
        " later messages are not reported as overlapping it. A terminal event"
        " with no open run is ignored and reported, including a RUN_ERROR right"
        " after RUN_FINISHED (§5.7, §11).",
        s.steps,
        _timeline(
            13,
            [
                _bot("a0", "Welcome.", None),
                _bot("o1", "Stray", None),
                _user("u1", "Hi", "t1"),
            ],
            {"t1": "succeeded"},
        ),
    )


@_tolerance("run-started-while-open")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_delta("a1", "Part"))
    s.add(_tool_start("x1", "Working…"))
    s.add(
        _run_started(
            "t2", {"source": "intent", "clientTurnId": "k2", "intent": "summarize_page"}
        ),
        Outcome("applied", reported=True),
    )
    s.add(
        _run_started(
            "t2", {"source": "intent", "clientTurnId": "k2", "intent": "summarize_page"}
        ),
        SKIPPED,
    )
    s.add(_start("a2"))
    s.add(_delta("a2", "Fresh start."))
    s.add(_end("a2"))
    s.add(_run_finished("t2"))
    return Tolerance(
        "RUN_STARTED while a run is open closes the open run as failed, closing"
        " its open items, then starts the new run; a RUN_STARTED for a turn that"
        " already started is skipped (§5.7).",
        s.steps,
        _timeline(
            10,
            [
                _bot("a1", "Part", "t1"),
                _tool("x1", "Working…", "t1"),
                _chip("t2", "summarize_page"),
                _bot("a2", "Fresh start.", "t2"),
            ],
            {"t1": "failed", "t2": "succeeded"},
        ),
    )


@_tolerance("terminal-closes-open-items")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_delta("a1", "Half"))
    s.add(_tool_start("x1", "Looking…"))
    s.add(_run_finished("t7"), SKIPPED)
    s.add(_run_finished("t1", "cancelled"), Outcome("applied", reported=True))
    s.add(_tool_end("x1"), SKIPPED)
    s.add(_tool_result("r1", "x1"))
    s.add(_end("a1"), SKIPPED)
    s.add(_run_started("t2", _text_info("k2")))
    s.add(_start("a2"))
    s.add(_delta("a2", "Oops"))
    s.add(
        _run_error("turn_failed", "Something failed."),
        Outcome("applied", reported=True),
    )
    return Tolerance(
        "A terminal event closes the items its run left open and is reported; a"
        " RUN_FINISHED for another run is ignored. An end that arrives for an"
        " item the terminal event already closed is dropped, while the tool"
        " call's result is still taken. A RUN_ERROR without retryable uses its"
        " code's default (§5.7, §9.3).",
        s.steps,
        _timeline(
            13,
            [
                _bot("a1", "Half", "t1"),
                _tool("x1", "Looking…", "t1"),
                _bot("a2", "Oops", "t2"),
                _error("t2", "turn_failed", "Something failed.", retryable=True),
            ],
            {"t1": "cancelled", "t2": "failed"},
        ),
    )


@_tolerance("unknown-and-closed-ids")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_delta("ghost", "x"), SKIPPED)
    s.add(_end("ghost"), SKIPPED)
    s.add(_tool_end("ghost_tool"), SKIPPED)
    s.add(_tool_result("r9", "ghost_tool"), SKIPPED)
    s.add(_start("a1"))
    s.add(_delta("a1", "Done"))
    s.add(_end("a1"))
    s.add(_delta("a1", " and more"), SKIPPED)
    s.add(_end("a1"), SKIPPED)
    s.add(_tool_start("x1", "Checking…"))
    s.add(_tool_result("r1", "x1"), SKIPPED)
    s.add(_tool_end("x1"))
    s.add(_tool_result("r1", "x1"))
    s.add(_tool_result("r2", "x1"), SKIPPED)
    s.add(_tool_end("x1"), SKIPPED)
    s.add(_start("r1"), SKIPPED)
    s.add(_run_finished("t1"))
    return Tolerance(
        "Content or an end for an unknown or closed message, and an end or a"
        " result for an unknown or closed tool call, are dropped and reported;"
        " so is a result that comes before its call's end or a second time"
        "; an id a result already uses cannot start a message (§5.7).",
        s.steps,
        _timeline(
            18,
            [_bot("a1", "Done", "t1"), _tool("x1", "Checking…", "t1")],
            {"t1": "succeeded"},
        ),
    )


@_tolerance("card-reader-rules")
def _() -> Tolerance:
    pick = _actions(("one", "One", "primary"))
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_delta("a1", "Pick one."))
    s.add(_end("a1"))
    s.add(
        _snapshot("cardA", "confirm", _answered(_SAVE, _SAVE_DATA, "yes", "Done.")),
        Outcome("applied", reported=True),
    )
    s.add(_snapshot("cardA", "confirm", _expired(_SAVE, _SAVE_DATA)), SKIPPED)
    s.add(_snapshot("cardB", "pick", _open(pick, {"n": 1})))
    s.add(
        _snapshot("cardB", "pick", _open(pick, {"n": 2})),
        Outcome("applied", reported=True),
    )
    s.add(_snapshot("cardB", "review", _open(pick, {"n": 9})), SKIPPED)
    s.add(_snapshot("a1", "pick", _open(pick, {"n": 3})), SKIPPED)
    s.add(_start("cardB"), SKIPPED)
    s.add(
        _snapshot("cardB", "review", _answered(pick, {"n": 2}, "one", None)),
        SKIPPED,
    )
    s.add(_run_finished("t1"))
    return Tolerance(
        "A card whose first snapshot is not open is created in that state; a"
        " snapshot after a final state is skipped; a second open snapshot updates"
        " the card in place; an id already used by another item kind is skipped;"
        " a snapshot with another card kind, open or final, is skipped and the"
        " card keeps its kind, data and state. Each is reported (§5.7).",
        s.steps,
        _timeline(
            13,
            [
                _bot("a1", "Pick one.", "t1"),
                _card(
                    "cardA",
                    "confirm",
                    "summary",
                    _answered(_SAVE, _SAVE_DATA, "yes", "Done."),
                    "t1",
                ),
                _card("cardB", "pick", "card", _open(pick, {"n": 2}), "t1"),
            ],
            {"t1": "succeeded"},
        ),
    )


@_tolerance("card-inside-message")
def _() -> Tolerance:
    ok = _actions(("ok", "OK", "primary"))
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_delta("a1", "Two notices follow."))
    s.add(
        _snapshot("cardM", "notice", _open(ok, {"n": 1})),
        Outcome("applied", reported=True),
    )
    s.add(
        _snapshot("cardM", "notice", _expired(ok, {"n": 1})),
        Outcome("applied", reported=True),
    )
    s.add(
        _snapshot("cardM", "notice", {"state": "pending_review", "actions": ok}),
        SKIPPED,
    )
    s.add(
        _snapshot("cardN", "notice", _open(ok, {"n": 2})),
        Outcome("applied", reported=True),
    )
    s.add(
        _snapshot("cardP", "review", {"state": "pending_review", "actions": ok}),
    )
    s.add(_end("a1"))
    s.add(_run_finished("t1"))
    return Tolerance(
        "An open or expired card snapshot between a message's START and END is"
        " applied and reported (§5.6 rule 22, §5.7): an expiry with the newer card"
        " of its kind (rule 20) and a lone new card alike. A snapshot in an"
        " unknown state there is an open-set fallback (§1.4), applied without a"
        " report, unless its card is already in a final state: then it is skipped"
        " and reported like any snapshot after a final state. The cards keep the"
        " positions of their first snapshots.",
        s.steps,
        _timeline(
            10,
            [
                _bot("a1", "Two notices follow.", "t1"),
                _card("cardM", "notice", "hidden", _expired(ok, {"n": 1}), "t1"),
                _card("cardN", "notice", "card", _open(ok, {"n": 2}), "t1"),
                _card("cardP", "review", "hidden", {"state": "pending_review"}, "t1"),
            ],
            {"t1": "succeeded"},
        ),
    )


@_tolerance("duplicate-starts-and-overlap")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_start("a1"), SKIPPED)
    s.add(_start("a2"), Outcome("applied", reported=True))
    s.add(_delta("a1", "A"))
    s.add(_delta("a2", "B"))
    s.add(_end("a1"))
    s.add(_end("a2"))
    s.add(_tool_start("x1", "One…"))
    s.add(_tool_start("x1", "Again…"), SKIPPED)
    s.add(_tool_end("x1"))
    s.add(_tool_result("r1", "x1"))
    s.add(_run_finished("t1"))
    return Tolerance(
        "A second start for an id already started is skipped; a message that"
        " starts while another is open is applied and both stay open. Both are"
        " reported (§5.7).",
        s.steps,
        _timeline(
            13,
            [_bot("a1", "A", "t1"), _bot("a2", "B", "t1"), _tool("x1", "One…", "t1")],
            {"t1": "succeeded"},
        ),
    )


@_tolerance("dequeued-turn-starts")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_queued("t2", _text_info("k2"), "Later"))
    s.add(_dequeued("t2", "cancelled"))
    s.add(_run_finished("t1"))
    s.add(_run_started("t2", _text_info("k2")), Outcome("applied", reported=True))
    s.add(_start("u2", "user"))
    s.add(_delta("u2", "Later"))
    s.add(_end("u2"))
    s.add(_run_finished("t2"))
    s.add(_run_started("t1", _text_info("k1")), SKIPPED)
    return Tolerance(
        "A RUN_STARTED for a turn that turn_dequeued removed is applied and"
        " reported: the turn runs after all. A RUN_STARTED for a turn that"
        " already started is skipped (§5.7).",
        s.steps,
        _timeline(
            10,
            [_user("u2", "Later", "t2")],
            {"t1": "succeeded", "t2": "succeeded"},
        ),
    )


@_tolerance("steered-reader-rules")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_queued("t2", _text_info("k2"), "Later"))
    s.add(_queued("t3", _text_info("k3"), "Also"))
    s.add(_steered("t2", "u2"))
    s.add(_start("u2", "user"))
    s.add(_delta("u2", "Later"))
    s.add(_end("u2"))
    s.add(_steered("t2", "u9"), SKIPPED)
    s.add(_run_finished("t1"))
    s.add(_steered("t3", "u3"), Outcome("applied", reported=True))
    s.add(_run_started("t2", _text_info("k2")), Outcome("applied", reported=True))
    s.add(_run_finished("t2", "cancelled"))
    return Tolerance(
        "A steered turn's user message carries that turn's turnId, and the turn"
        " takes the status of the run that took it when that run ends. A second"
        " turn_dequeued for it is skipped, since it is no longer queued. A"
        " steered notice while no run is open is applied as cancelled and"
        " reported. A RUN_STARTED for a steered turn is applied and reported,"
        " like one for any turn turn_dequeued removed (§5.7); the turn then"
        " follows that run, here to cancelled.",
        s.steps,
        _timeline(
            12,
            [_user("u2", "Later", "t2")],
            {"t1": "succeeded", "t2": "cancelled", "t3": "cancelled"},
        ),
    )


@_tolerance("sent-now-reader-rules")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_queued("t2", _text_info("k2"), "First"))
    s.add(_queued("t3", _text_info("k3"), "Second"))
    s.add(_sent_now("t3"))
    s.add(_sent_now("t9"), SKIPPED)
    s.add(_run_finished("t1"))
    s.add(_run_started("t2", _text_info("k2")))
    s.add(_sent_now("t2"), SKIPPED)
    return Tolerance(
        "turn_sent_now leaves the pending turns in their order. A turn_sent_now for a"
        " turn that is not queued, unknown or already running, is skipped"
        " (§5.7).",
        s.steps,
        _timeline(
            8,
            [_pending_text("t3", "Second")],
            {"t1": "succeeded", "t2": "running", "t3": "queued"},
            open_run="t2",
        ),
    )


@_tolerance("steered-message-missing")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_queued("t2", _text_info("k2"), "Later"))
    s.add(_steered("t2", "u2"))
    s.add(_start("a1"))
    s.add(_delta("a1", "Sure."))
    s.add(_end("a1"))
    s.add(_run_finished("t1"))
    s.add(_run_started("t3", {"source": "server", "maxSeconds": 600}))
    s.add(_start("u2"))
    s.add(_delta("u2", "Done."))
    s.add(_end("u2"))
    s.add(_run_finished("t3"))
    return Tolerance(
        "Only the record right after a steered notice can be the steered turn's"
        " message. Here the user message never follows: the message that does"
        " follow, with another id, belongs to the open run, and a message with"
        " the steered id that starts in a later run belongs to that run (§5.7).",
        s.steps,
        _timeline(
            12,
            [_bot("a1", "Sure.", "t1"), _bot("u2", "Done.", "t3")],
            {"t1": "succeeded", "t2": "succeeded", "t3": "succeeded"},
        ),
    )


@_tolerance("queue-and-archive-rules")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_delta("a1", "Working"))
    s.add(
        _custom("acme.progress", {"pct": 50}),
        Outcome("applied", reported=True, app=True),
    )
    s.add(_custom("tack-kit.future", {"turnId": "t1"}), Outcome("applied", app=True))
    s.add(_queued("t2", _text_info("k2"), "Next"))
    s.add(_queued("t2", _text_info("k2"), "Next"), SKIPPED)
    s.add(_dequeued("t1", "cancelled"), SKIPPED)
    s.add(_dequeued("t5", "cancelled"), SKIPPED)
    s.add(_end("a1"))
    s.add(_run_finished("t1"))
    s.add(_run_started("t2", _text_info("k2")))
    s.add(_start("u2", "user"))
    s.add(_delta("u2", "Next"))
    s.add(_end("u2"))
    s.add(_custom("tack-kit.conversation_archived", {}))
    s.add(_custom("acme.late", {}), Outcome("applied", reported=True, app=True))
    s.add(_run_finished("t2"))
    s.add(_run_started("t3", {"source": "server"}), Outcome("applied", reported=True))
    s.add(_run_finished("t3"), Outcome("applied", reported=True))
    return Tolerance(
        "An app CUSTOM inside an open message is applied and reported; a"
        " tack-kit name this version does not define is applied there without a"
        " report, because a later patch may write it there; turn_queued for a"
        " known turn and turn_dequeued for a turn that is not"
        " queued are skipped; after conversation_archived, every event except its"
        " run's terminal event is applied and reported (§5.7).",
        s.steps,
        _timeline(
            20,
            [_bot("a1", "Working", "t1"), _user("u2", "Next", "t2")],
            {"t1": "succeeded", "t2": "succeeded", "t3": "succeeded"},
            archived=True,
        ),
    )


@_tolerance("archive-reader-rules")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_start("a1"))
    s.add(_delta("a1", "Partial"))
    s.add(
        _custom("tack-kit.conversation_archived", {}),
        Outcome("applied", reported=True),
    )
    s.add(_custom("tack-kit.conversation_archived", {}), SKIPPED)
    s.add(_run_finished("t1", "cancelled"), Outcome("applied", reported=True))
    s.add(
        _event("STATE_SNAPSHOT", snapshot={}),
        Outcome("unknown", reported=True, app=True),
    )
    s.add(_run_started("t9", {"source": "server"}), Outcome("applied", reported=True))
    s.add(_custom("tack-kit.conversation_archived", {}), SKIPPED)
    s.add(_run_finished("t9"), Outcome("applied", reported=True))
    return Tolerance(
        "conversation_archived inside an open message is applied and reported;"
        " the run's terminal event closes the message and is reported for that"
        " reason. A second archive notice is skipped. An unknown event type"
        " after the notice reaches the app and is reported. A later server run"
        " is applied and reported, and a further archive notice in it is"
        " skipped (§5.7).",
        s.steps,
        _timeline(
            10,
            [_bot("a1", "Partial", "t1")],
            {"t1": "cancelled", "t9": "succeeded"},
            archived=True,
        ),
    )


@_tolerance("archive-without-run")
def _() -> Tolerance:
    s = _Steps()
    s.add(_tool_start("x1", "Checking…"))
    s.add(
        _custom("tack-kit.conversation_archived", {}),
        Outcome("applied", reported=True),
    )
    s.add(_run_finished("t1", "cancelled"), SKIPPED)
    return Tolerance(
        "conversation_archived while no run is open and a tool call is open is"
        " applied and reported, and it closes the tool call itself, because no"
        " RUN_STARTED follows an archive. A terminal event after it finds no"
        " open run and is skipped (§5.7).",
        s.steps,
        _timeline(3, [_tool("x1", "Checking…", None)], {}, archived=True),
    )


@_tolerance("run-error-retryable-defaults")
def _() -> Tolerance:
    s = _Steps()
    s.add(_run_started("t1", _text_info("k1")))
    s.add(_run_error("turn_timeout", "Too slow."))
    s.add(_run_started("t2", _text_info("k2")))
    s.add(
        _event(
            "RUN_ERROR",
            code="quota_exceeded",
            message="You are out of credits.",
            metadata={"acme": {"trace": "abc"}},
        )
    )
    s.add(_run_started("t3", _text_info("k3")))
    s.add(_run_error("turn_lost", "Lost.", retryable=False))
    s.add(_run_started("t4", _text_info("k4")))
    s.add(_run_error("quota_exceeded", "Try later.", retryable=True))
    return Tolerance(
        "RUN_ERROR draws an error line. Without retryable, the library codes"
        " default to true and app codes to false; an explicit value always wins"
        " (§9.3).",
        s.steps,
        _timeline(
            8,
            [
                _error("t1", "turn_timeout", "Too slow.", retryable=True),
                _error(
                    "t2", "quota_exceeded", "You are out of credits.", retryable=False
                ),
                _error("t3", "turn_lost", "Lost.", retryable=False),
                _error("t4", "quota_exceeded", "Try later.", retryable=True),
            ],
            {"t1": "failed", "t2": "failed", "t3": "failed", "t4": "failed"},
        ),
    )


def _dump(value: Json) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


# Read off each log by hand: a run start where no run, message, tool call or
# card is open and no other turn waits (CONTRACT.md §7.6).
CLEAN_STARTS: Final[dict[str, tuple[int, ...]]] = {
    "archive-running-server-run": (1, 9),
    "archive-while-busy": (1,),
    "archive-while-idle": (1, 9),
    "cancel-mid-message": (1, 13, 22),
    "paused-queue-remove-and-send-now": (1,),
    "archive-while-paused": (1,),
    "cancel-queued-during-recovery": (1, 12),
    "card-answer-during-open-message": (1, 21),
    "card-answered-no-summary": (1,),
    "card-dismiss-hidden": (1,),
    "card-during-tool-call": (1,),
    "card-expired-by-newer": (1,),
    "card-open-answered": (1,),
    "intent-chip": (1, 9),
    "queued-then-dequeued": (1,),
    "queued-two-text-turns-fifo": (1, 22),
    "run-error-turn-lost": (1, 10),
    "send-now-ahead-of-server-run": (1, 11, 19),
    "send-now-behind-a-server-run": (1,),
    "send-now-into-a-steering-run": (1,),
    "send-now-sends-the-queue-together": (1, 31),
    "server-run-custom": (1, 9),
    "server-run-held-behind-user-turns": (1, 22),
    "steer-into-server-run": (1, 9),
    "steer-mid-run": (1, 23),
    "steered-run-cancelled": (1,),
    "text-turn": (1,),
    "timeout-starts-queued": (1, 10),
    "tool-call-overlap": (1,),
    "tool-without-label": (1,),
    "turn-durations": (1, 6),
    "turn-failed": (1,),
    "turn-timeout": (1,),
}
"""The clean starts of each valid log, keyed by the log's name."""


def render_timeline(
    build: Callable[[], Checkpoints], clean_starts: tuple[int, ...]
) -> str:
    """Render one valid log's expected timelines and its clean starts."""
    checkpoints = [{"afterSeq": seq, "timeline": timeline} for seq, timeline in build()]
    return _dump({"checkpoints": checkpoints, "cleanStarts": list(clean_starts)})


def render_tolerance(build: Callable[[], Tolerance]) -> str:
    """Render one tolerance fixture."""
    tolerance = build()
    steps: list[Json] = []
    for record, outcome in tolerance.steps:
        step: dict[str, Json] = {"record": record, "result": outcome.result}
        step["reported"] = outcome.reported
        step["app"] = outcome.app
        steps.append(step)
    return _dump(
        {
            "description": tolerance.description,
            "steps": steps,
            "timeline": tolerance.timeline,
        }
    )


def describe_tolerance() -> list[tuple[str, str]]:
    """List each tolerance fixture with its description."""
    return [(name, build().description) for name, build in TOLERANCE.items()]
