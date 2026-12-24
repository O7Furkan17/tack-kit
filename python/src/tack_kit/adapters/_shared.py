"""What the model adapters share."""

from tack_kit.turns import HistoryItem, TurnError


def alternating(history: tuple[HistoryItem, ...]) -> list[tuple[str, str]]:
    """The history as (role, text) pairs that start with the user and alternate."""
    # Some chat templates refuse two messages of one role in a row, or a first
    # message from the assistant; a failed turn or a steer leaves both.
    merged: list[tuple[str, str]] = []
    for item in history:
        if not item.text:
            continue
        if merged and merged[-1][0] == item.role:
            merged[-1] = (item.role, f"{merged[-1][1]}\n\n{item.text}")
        elif merged or item.role == "user":
            merged.append((item.role, item.text))
    return merged


def ended() -> TurnError:
    """The error for an answer that stopped before the model finished it."""
    return TurnError(
        "model_stream_ended",
        "The model's answer was cut off. Try again.",
        retryable=True,
    )


def unavailable() -> TurnError:
    """The error for a model server that cannot be reached or failed."""
    return TurnError(
        "model_unavailable",
        "The model server is unavailable. Try again.",
        retryable=True,
    )


def refused() -> TurnError:
    """The error for an answer the model declined to give."""
    return TurnError(
        "model_refused",
        "The model declined to answer this request.",
        retryable=False,
    )


def status_error(status: int) -> TurnError:
    """The error for a model server's HTTP status.

    408 and 409 count as passing failures: a timeout or a conflict may not
    happen again.
    """
    if status in (401, 403):
        return TurnError(
            "model_auth_failed",
            "The model server refused the credentials.",
            retryable=False,
        )
    if status == 404:
        return TurnError(
            "model_not_found",
            "The model is not available on its server.",
            retryable=False,
        )
    if status == 429:
        return TurnError(
            "model_rate_limited",
            "The model is busy. Try again shortly.",
            retryable=True,
        )
    if status < 500 and status not in (408, 409):
        return TurnError(
            "model_request_refused",
            "The model server refused the request.",
            retryable=False,
        )
    return unavailable()
