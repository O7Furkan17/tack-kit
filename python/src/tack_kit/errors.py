"""The errors the server answers and ends runs with (CONTRACT.md §9.2, §9.3)."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from tack_kit.contract import ErrorBody


@dataclass(frozen=True)
class ErrorSpec:
    """How the server answers with one error code.

    `message` is fixed and safe to show users (§9.1).
    """

    status: int
    message: str


ERRORS: Final[Mapping[str, ErrorSpec]] = MappingProxyType(
    {
        "contract_unsupported": ErrorSpec(
            400, "This contract version is not supported."
        ),
        "unauthorized": ErrorSpec(401, "Sign in to continue."),
        "forbidden": ErrorSpec(403, "You do not have access to this."),
        "not_found": ErrorSpec(404, "Not found."),
        "scope_not_found": ErrorSpec(404, "This chat is not available."),
        "conversation_not_found": ErrorSpec(404, "This conversation was not found."),
        "turn_not_found": ErrorSpec(404, "This message was not found."),
        "card_not_found": ErrorSpec(404, "This card was not found."),
        "method_not_allowed": ErrorSpec(405, "This method is not allowed here."),
        "conversation_archived": ErrorSpec(409, "This conversation is archived."),
        "idempotency_conflict": ErrorSpec(
            409, "This request does not match the earlier one with the same key."
        ),
        "card_answered": ErrorSpec(409, "This card was already answered."),
        "card_expired": ErrorSpec(409, "A newer card replaced this one."),
        "turn_not_cancellable": ErrorSpec(409, "This message cannot be stopped."),
        "turn_not_sendable": ErrorSpec(409, "This message cannot be sent now."),
        "cursor_ahead": ErrorSpec(409, "The conversation needs to be reloaded."),
        "body_too_large": ErrorSpec(413, "The request is too large."),
        "unsupported_media_type": ErrorSpec(415, "The request must be JSON."),
        "invalid_request": ErrorSpec(422, "The request is not valid."),
        "card_action_unknown": ErrorSpec(422, "This action is not on the card."),
        "intent_unknown": ErrorSpec(422, "This action is not available here."),
        "invalid_args": ErrorSpec(422, "The details you sent are not valid."),
        "turn_queue_full": ErrorSpec(
            429, "Too many messages are waiting. Try again shortly."
        ),
        "rate_limited": ErrorSpec(429, "Too many requests. Try again later."),
        "internal": ErrorSpec(500, "Something went wrong."),
        "unavailable": ErrorSpec(503, "The service is unavailable. Try again later."),
    }
)
"""Every HTTP error code of §9.2 with its status and message."""

RUN_ERRORS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "turn_failed": "Something went wrong. Please try again.",
        "turn_lost": "The reply stopped unexpectedly. Please try again.",
        "turn_timeout": "This took too long. Please try again.",
    }
)
"""The library's `RUN_ERROR` codes with their messages (§9.3)."""


class TackKitError(Exception):
    """An error the server answers with a §9.2 code."""

    def __init__(self, code: str) -> None:
        """Create the error for a code.

        Raises:
            ValueError: If the code is not one of §9.2.
        """
        spec = ERRORS.get(code)
        if spec is None:
            raise ValueError(f"unknown error code: {code}")
        super().__init__(code)
        self.code = code
        self.status = spec.status
        self.message = spec.message


def error_body(error: TackKitError) -> ErrorBody:
    """The body of the error response.

    `retryable` is left out, so the client applies the code's default (§9.2).
    """
    return ErrorBody(code=error.code, message=error.message)
