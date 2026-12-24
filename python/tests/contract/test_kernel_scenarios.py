from collections.abc import Sequence
from typing import Any

import pytest
from test_fixtures import FIXTURES_DIR

from kernel_harness import CALLER, Conversation
from tack_kit.contract import CardAction, CardSource, IntentSource, TextSource
from tack_kit.contract.fixtures import VALID_SUFFIX
from tack_kit.log.kernel import (
    Accept,
    AppEvent,
    Archive,
    Cancel,
    CardOpen,
    Command,
    Delta,
    Emit,
    Fail,
    Finish,
    MessageEnd,
    MessageStart,
    Recover,
    Renew,
    SendNow,
    StartServerRun,
    Steer,
    ToolEnd,
    ToolStart,
)
from tack_kit.settings import Settings

# The commands of each scenario, written by hand, 100 ms apart unless stated.
_Step = Command | tuple[Command, int]


def _text(key: str, text: str, *, seconds: int = 600) -> Accept:
    info = TextSource(client_turn_id=key, max_seconds=seconds)
    return Accept(CALLER, info, meaning_hash=key, text=text)


def _intent(
    key: str, intent: str, label: str | None = None, *, seconds: int = 600
) -> Accept:
    info = IntentSource(
        client_turn_id=key, intent=intent, label=label, max_seconds=seconds
    )
    return Accept(CALLER, info, meaning_hash=key)


def _answer(key: str, card_id: str, action: str, summary: str | None = None) -> Accept:
    info = CardSource(
        max_seconds=600, client_turn_id=key, card_id=card_id, action=action
    )
    return Accept(CALLER, info, meaning_hash=key, summary=summary)


def _emit(turn_id: str, op: Any) -> Emit:
    return Emit(turn_id, (op,))


def _say(turn_id: str, *deltas: str) -> list[_Step]:
    # Each event of a reply is an append of its own.
    return [
        _emit(turn_id, MessageStart()),
        *(_emit(turn_id, Delta(delta)) for delta in deltas),
        _emit(turn_id, MessageEnd()),
    ]


def _heartbeats(turn_id: str) -> list[_Step]:
    # Keeps a 30 s lease past a 600 s deadline.
    return [(Renew(turn_id), 25_000)] * 23


_SAVE = CardOpen(
    "confirm",
    (
        CardAction(id="no", label="Not now", role="dismiss"),
        CardAction(id="yes", label="Save summary", role="primary"),
    ),
    {"title": "Save the summary?"},
)
_DELETE = CardOpen(
    "confirm_delete",
    (
        CardAction(id="keep", label="Keep it", role="dismiss"),
        CardAction(id="delete", label="Delete note", role="danger"),
    ),
    {"note": "Meeting notes, 3 March"},
)
_DRAFT_ACTIONS = (
    CardAction(id="discard", label="Discard", role="dismiss"),
    CardAction(id="edit", label="Edit", role="secondary"),
    CardAction(id="send", label="Send", role="primary"),
)

# Mints t1, u1, a1 and card1.
_SUMMARIZE_WITH_CARD: list[_Step] = [
    _text("k1", "Summarize this page."),
    *_say("t1", "The page has three sections: setup, usage and upgrades."),
    _emit("t1", _SAVE),
    Finish("t1"),
]

_SECOND = "Also check the second page."
_THIRD = "Then compare them."
_SUMMARIZE = _intent("k2", "summarize_page", "Summarize this page")

_SCENARIOS: dict[str, tuple[str, Settings, Sequence[_Step]]] = {
    "turn-durations": (
        "t1 u1 t2 a1",
        Settings(),
        [
            _text("k1", "Is the status page up?", seconds=5),
            # The deadline passes at 5 100 ms, the lease at 30 100.
            (Recover(), 5_100),
            _intent("k2", "deep_search", "Search in depth", seconds=7_200),
            # Keeps the lease for an hour.
            *[(Renew("t2"), 25_000)] * 144,
            *_say("t2", "I found three reports on the outage."),
            Finish("t2"),
        ],
    ),
    "text-turn": (
        "t1 u1 a1",
        Settings(),
        [
            _text("k1", "What does this page cover?"),
            *_say("t1", "It covers ", "installation, ", "configuration and upgrades."),
            Finish("t1"),
        ],
    ),
    "tool-call-overlap": (
        "t1 u1 a1 x1 x2 r1 r2",
        Settings(),
        [
            _text("k1", "Compare the two plans."),
            _emit("t1", MessageStart()),
            _emit("t1", ToolStart("Reading the pricing page\u2026", in_message=True)),
            _emit("t1", ToolStart("Searching the help center\u2026")),
            _emit("t1", Delta("Both plans include support. ")),
            _emit("t1", ToolEnd("x1")),
            _emit("t1", Delta("The basic plan has fewer seats")),
            _emit("t1", ToolEnd("x2")),
            _emit("t1", Delta(" and no single sign-on.")),
            _emit("t1", MessageEnd()),
            Finish("t1"),
        ],
    ),
    "tool-without-label": (
        "t1 u1 x1 r1 a1",
        Settings(),
        [
            _text("k1", "When was this page last changed?"),
            _emit("t1", ToolStart("Checking the page history\u2026")),
            _emit("t1", ToolEnd("x1")),
            *_say("t1", "It was last changed on 3 March."),
            Finish("t1"),
        ],
    ),
    "intent-chip": (
        "t1 x1 r1 a1 t2 a2",
        Settings(),
        [
            _intent("k1", "summarize_page", "Summarize this page"),
            _emit("t1", ToolStart("Reading the page\u2026")),
            _emit("t1", ToolEnd("x1")),
            *_say("t1", "The page has three sections."),
            Finish("t1"),
            _intent("k2", "refresh_context"),
            *_say("t2", "Done. I read the page again."),
            Finish("t2"),
        ],
    ),
    "card-open-answered": (
        "t1 u1 a1 card1 t2 a2",
        Settings(),
        [
            *_SUMMARIZE_WITH_CARD,
            _answer("k2", "card1", "yes", "Summary saved."),
            *_say("t2", "Saved. You can find it under Notes."),
            Finish("t2"),
        ],
    ),
    "card-dismiss-hidden": (
        "t1 u1 a1 card1 t2 a2",
        Settings(),
        [
            *_SUMMARIZE_WITH_CARD,
            _answer("k2", "card1", "no", "Not saved."),
            *_say("t2", "All right, I did not save it."),
            Finish("t2"),
        ],
    ),
    "card-answered-no-summary": (
        "t1 u1 a1 card1 t2 a2",
        Settings(),
        [
            _text("k1", "Delete my old meeting note."),
            *_say("t1", "Please confirm."),
            _emit("t1", _DELETE),
            Finish("t1"),
            _answer("k2", "card1", "delete"),
            *_say("t2", "The note is deleted."),
            Finish("t2"),
        ],
    ),
    "card-expired-by-newer": (
        "t1 u1 a1 card1 t2 u2 a2 card2 t3 a3",
        Settings(),
        [
            _text("k1", "Draft a reply to this thread."),
            *_say("t1", "Here is a draft."),
            _emit(
                "t1",
                CardOpen(
                    "reply_draft",
                    _DRAFT_ACTIONS,
                    {"draft": "Thanks for the update. I will review it."},
                ),
            ),
            Finish("t1"),
            _text("k2", "Make it shorter."),
            *_say("t2", "Here is a shorter draft."),
            _emit(
                "t2",
                CardOpen(
                    "reply_draft", _DRAFT_ACTIONS, {"draft": "Thanks, will review."}
                ),
            ),
            Finish("t2"),
            _answer("k3", "card2", "send", "Reply sent."),
            *_say("t3", "Sent."),
            Finish("t3"),
        ],
    ),
    "card-answer-during-open-message": (
        "t1 u1 a1 card1 t2 u2 a2 t3 a3",
        Settings(),
        [
            *_SUMMARIZE_WITH_CARD,
            _text("k2", "Also list the open questions."),
            _emit("t2", MessageStart()),
            _emit("t2", Delta("The open questions are ")),
            _answer("k3", "card1", "yes", "Summary saved."),
            _emit("t2", Delta("pricing and support hours.")),
            _emit("t2", MessageEnd()),
            Finish("t2"),
            *_say("t3", "I saved the summary."),
            Finish("t3"),
        ],
    ),
    "card-during-tool-call": (
        "t1 u1 x1 card1 r1 a1",
        Settings(),
        [
            _text("k1", "Delete my old meeting note."),
            _emit("t1", ToolStart("Finding the note\u2026")),
            _emit("t1", _DELETE),
            _emit("t1", ToolEnd("x1")),
            *_say("t1", "Please confirm."),
            Finish("t1"),
        ],
    ),
    "queued-two-text-turns-fifo": (
        "t1 u1 x1 t2 t3 r1 a1 u2 a2 u3 a3",
        Settings(),
        [
            _text("k1", "Check the first page."),
            _emit("t1", ToolStart("Reading the first page\u2026")),
            _text("k2", _SECOND),
            _text("k3", _THIRD),
            _emit("t1", ToolEnd("x1")),
            *_say("t1", "The first page lists five steps."),
            Finish("t1"),
            *_say("t2", "The second page lists three steps."),
            Finish("t2"),
            *_say("t3", "The second page leaves out the setup steps."),
            Finish("t3"),
        ],
    ),
    "queued-then-dequeued": (
        "t1 u1 a1 t2",
        Settings(),
        [
            _text("k1", "Translate this page into French."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Voici la traduction. ")),
            _text("k2", "Actually, make it German."),
            _emit("t1", Delta("La page explique l'installation.")),
            Cancel("t2"),
            _emit("t1", MessageEnd()),
            Finish("t1"),
        ],
    ),
    "cancel-mid-message": (
        "t1 u1 a1 x1 t2 r1 t3 u2 a2 u3 a3",
        Settings(),
        [
            _text("k1", "Write a long summary of this page."),
            _emit("t1", MessageStart()),
            _emit("t1", ToolStart("Reading the page\u2026", in_message=True)),
            _emit("t1", Delta("The page starts with ")),
            _text("k2", "Stop, just give me the title."),
            Cancel("t1"),
            _text("k3", "Then the first heading."),
            *_say("t2", "The title is \u201cGetting started\u201d."),
            Finish("t2"),
            *_say("t3", "The first heading is \u201cInstall\u201d."),
            Finish("t3"),
        ],
    ),
    "paused-queue-remove-and-send-now": (
        "t1 u1 a1 t2 t3 t4 s1 u2 u3 a2",
        Settings(),
        [
            _text("k1", "Summarize this page."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("This page ")),
            _text("k2", "Shorter, please."),
            _text("k3", "And in French."),
            _text("k4", "Add a title."),
            Cancel("t1"),
            Cancel("t4"),
            SendNow("t3"),
            *_say("t2", "Une page courte."),
            Finish("t2"),
        ],
    ),
    "archive-while-paused": (
        "t1 u1 a1 t2 s1",
        Settings(),
        [
            _text("k1", "Summarize this page."),
            _emit("t1", MessageStart()),
            _text("k2", "Thanks."),
            Cancel("t1"),
            Archive(),
        ],
    ),
    "archive-while-busy": (
        "t1 u1 a1 card1 t2 u2 a2 x1 t3 t4 r1",
        Settings(),
        [
            *_SUMMARIZE_WITH_CARD,
            _text("k2", "Now list the action items."),
            _emit("t2", MessageStart()),
            _emit("t2", Delta("The action items are ")),
            _emit("t2", ToolStart("Searching the page\u2026")),
            _text("k3", "And who owns them?"),
            _answer("k4", "card1", "yes", "Summary saved."),
            Archive(),
        ],
    ),
    "archive-while-idle": (
        "t1 u1 a1 t2",
        Settings(),
        [
            _text("k1", "Hello!"),
            *_say("t1", "Hello! How can I help?"),
            Finish("t1"),
            Archive(),
        ],
    ),
    "run-error-turn-lost": (
        "t1 u1 a1 t2 a2",
        Settings(lease_ttl_ms=200),
        [
            _text("k1", "Explain the setup steps."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("First, install ")),
            _SUMMARIZE,
            Recover(),
            *_say("t2", "The page has three sections."),
            Finish("t2"),
        ],
    ),
    "turn-timeout": (
        "t1 u1 x1 x2 r1 r2",
        Settings(),
        [
            _text("k1", "Find every mention of pricing."),
            _emit("t1", ToolStart("Searching the site\u2026")),
            _emit("t1", ToolStart("Searching the help center\u2026")),
            *_heartbeats("t1"),
            (Recover(), 25_100),
        ],
    ),
    "timeout-starts-queued": (
        "t1 u1 a1 t2 u2 a2",
        Settings(),
        [
            _text("k1", "Check every page for broken links."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Checking ")),
            _text("k2", "Only the first page, please."),
            *_heartbeats("t1"),
            (Recover(), 25_100),
            *_say("t2", "The first page has no broken links."),
            Finish("t2"),
        ],
    ),
    "turn-failed": (
        "t1 u1 a1",
        Settings(),
        [
            _text("k1", "Summarize this page."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("The page ")),
            Fail("t1"),
        ],
    ),
    "cancel-queued-during-recovery": (
        "t1 u1 a1 t2 t3 a3",
        Settings(lease_ttl_ms=250),
        [
            _text("k1", "Summarize the release notes."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("The release ")),
            _text("k2", "Skip the fixes."),
            _intent("k3", "refresh_context"),
            Cancel("t2"),
            *_say("t3", "Done. I read the page again."),
            Finish("t3"),
        ],
    ),
    "server-run-custom": (
        "t1 u1 a1 t2",
        Settings(),
        [
            _text("k1", "What changed since yesterday?"),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Two pages changed. I am preparing a report.")),
            (StartServerRun("report"), 0),
            _emit("t1", MessageEnd()),
            Finish("t1"),
            _emit(
                "t2",
                AppEvent(
                    "acme.report_ready",
                    {"reportId": "rep_17", "pages": 3, "note": None},
                ),
            ),
            Finish("t2"),
        ],
    ),
    "server-run-held-behind-user-turns": (
        "t1 u1 a1 t2 s1 t3 u2 a2 a3",
        Settings(),
        [
            _text("k1", "Summarize the changes."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Three pages changed.")),
            _text("k2", "And list the authors."),
            (StartServerRun("digest"), 0),
            _intent("k3", "refresh_context"),
            _emit("t1", MessageEnd()),
            Finish("t1"),
            *_say("t2", "Ana and Ben wrote them."),
            Finish("t2"),
            _emit("s1", AppEvent("acme.digest_ready", {"digestId": "dg_4"})),
            Finish("s1"),
            *_say("t3", "Done. I read the page again."),
            Finish("t3"),
        ],
    ),
    "archive-running-server-run": (
        "t1 u1 a1 s1 t2",
        Settings(),
        [
            _text("k1", "Any news?"),
            *_say("t1", "Not yet. I will check the feeds."),
            (StartServerRun("sync"), 0),
            Finish("t1"),
            _emit("s1", AppEvent("acme.sync_started", {"feeds": 2})),
            _text("k2", "Show me the news."),
            Archive(),
        ],
    ),
    "steer-mid-run": (
        "t1 u1 x1 t2 t3 t4 r1 u2 u3 a1 a2",
        Settings(),
        [
            _text("k1", "Draft the release note."),
            _emit("t1", ToolStart("Reading the changes")),
            _text("k2", "Use bullet points."),
            _text("k3", "And keep it short."),
            _intent("k4", "refresh_context"),
            _emit("t1", ToolEnd("x1")),
            Steer("t1"),
            *_say("t1", "- Three fixes.\n- One new setting."),
            Finish("t1"),
            *_say("t4", "Done. I read the page again."),
            Finish("t4"),
        ],
    ),
    "steer-into-server-run": (
        "t1 u1 a1 s1 t2 u2 a2",
        Settings(),
        [
            _text("k1", "Send me the weekly digest."),
            *_say("t1", "I will write it in a moment."),
            StartServerRun("digest"),
            (Finish("t1"), 0),
            _emit("s1", AppEvent("acme.digest_started", {"week": 49})),
            _text("k2", "Only the security fixes, please."),
            Steer("s1"),
            *_say("s1", "Two security fixes shipped this week."),
            Finish("s1"),
        ],
    ),
    "steered-run-cancelled": (
        "t1 u1 a1 t2 u2 a2",
        Settings(),
        [
            _text("k1", "Summarize the budget."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("The budget grew ")),
            _text("k2", "Compare it with last year."),
            _emit("t1", Delta("by four percent.")),
            _emit("t1", MessageEnd()),
            Steer("t1"),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Last year it ")),
            Cancel("t2"),
        ],
    ),
    "send-now-sends-the-queue-together": (
        "t1 u1 a1 t2 t3 t4 t5 u2 u3 a2 a4 u5 a5",
        Settings(),
        [
            _text("k1", "Summarise the March invoices."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("March had 14 invoices. ")),
            _text("k2", "Also list the unpaid ones."),
            _text("k3", "And give me the total."),
            _intent("k4", "refresh_context"),
            _text("k5", "Then export them."),
            SendNow("t3"),
            *_say("t2", "Two are unpaid: 7 and 12. The total is 4 120 EUR."),
            Finish("t2"),
            *_say("t4", "Done. I read the page again."),
            Finish("t4"),
            *_say("t5", "Exported to invoices-march.csv."),
            Finish("t5"),
        ],
    ),
    "send-now-into-a-steering-run": (
        "t1 u1 a1 t2 t3 u2 u3 a2",
        Settings(),
        [
            _text("k1", "Draft a reply to the supplier."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Dear supplier, thank you for ")),
            _text("k2", "Mention the late delivery."),
            _text("k3", "Keep it short."),
            SendNow("t3", steers=True),
            _emit("t1", MessageEnd()),
            Steer("t1"),
            *_say("t1", "Dear supplier, the order arrived late. Please confirm."),
            Finish("t1"),
        ],
    ),
    "send-now-behind-a-server-run": (
        "s1 t2 t3 t4 u2 u4 a2",
        Settings(),
        [
            StartServerRun("sync"),
            _text("k2", "Which invoices changed?"),
            _text("k3", "When?"),
            _text("k4", "And why?"),
            SendNow("t4"),
            Cancel("t3"),
            _emit("s1", AppEvent("acme.invoices_synced", {"count": 12})),
            Finish("s1"),
            *_say("t2", "Invoices 7 and 12 changed: both were paid."),
            Finish("t2"),
        ],
    ),
    "send-now-ahead-of-server-run": (
        "t1 u1 a1 s1 t2 u2 a2",
        Settings(),
        [
            _text("k1", "List every invoice of March."),
            _emit("t1", MessageStart()),
            _emit("t1", Delta("Invoice 1: ")),
            (StartServerRun("sync"), 50),
            (_text("k2", "Stop, just give me the total."), 50),
            SendNow("t2"),
            *_say("t2", "The total is 4 120 EUR."),
            Finish("t2"),
            _emit("s1", AppEvent("acme.invoices_synced", {"count": 12})),
            Finish("s1"),
        ],
    ),
}


def _valid_names() -> set[str]:
    return {
        path.name.removesuffix(VALID_SUFFIX)
        for path in (FIXTURES_DIR / "valid").glob(f"*{VALID_SUFFIX}")
    }


def test_every_valid_log_has_its_scenario() -> None:
    assert _SCENARIOS.keys() == _valid_names()


@pytest.mark.parametrize("name", _SCENARIOS)
def test_the_kernel_writes_the_valid_log_byte_for_byte(name: str) -> None:
    ids, settings, steps = _SCENARIOS[name]
    conversation = Conversation(ids.split(), settings)

    for item in steps:
        cmd, after_ms = item if isinstance(item, tuple) else (item, 100)
        conversation.do(cmd, after_ms=after_ms)
        assert conversation.state_in_log() == conversation.state_from_log()

    expected = (FIXTURES_DIR / "valid" / f"{name}{VALID_SUFFIX}").read_text("utf-8")
    assert conversation.log() == expected
    assert conversation.unused_ids() == []
