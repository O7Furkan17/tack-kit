"""What an application plugs into the server: who calls, and what it allows."""

from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Literal

from tack_kit.api.request import Headers
from tack_kit.contract import Capability, CardAction
from tack_kit.contract.wire import JsonObject

__all__ = [
    "Authenticate",
    "Caller",
    "CapabilityProvider",
    "CardKind",
    "Headers",
    "HealthProbe",
    "Intent",
    "ScopeCheck",
]


@dataclass(frozen=True)
class Caller:
    """An authenticated caller.

    Attributes:
        id: The caller's id; conversations belong to it.
        expires_at_ms: When the credential expires; a stream it opened closes
            then (CONTRACT.md §8.5). None when it does not expire.
    """

    id: str
    expires_at_ms: int | None = None


Authenticate = Callable[[Headers], Awaitable[Caller | None]]
"""Reads the caller from a request's headers; None answers `401 unauthorized`.

A cookie authenticator must also check `Origin` or `Sec-Fetch-Site` on every
`POST` (CONTRACT.md §7.10).
"""

ScopeCheck = Callable[[str, str, JsonObject | None], Awaitable[bool]]
"""Whether a caller may use a scope: `(caller_id, scope, context)` (§2.9 rule 2).

A denial answers `404 scope_not_found`, as for a scope that does not exist. On the
conversation list without `scope`, it leaves that scope's conversations out instead.
"""

CapabilityProvider = Callable[[str, str], Awaitable[Sequence[Capability]]]
"""The capabilities a caller sees in a scope: `(caller_id, scope)` (§7.7)."""

HealthProbe = Callable[[], Awaitable[bool]]
"""Whether the application can serve; False answers `503` on `/health`."""


@dataclass(frozen=True)
class Intent:
    """An action the client can start without typing (CONTRACT.md §7.4).

    An intent a capability lists is accepted without one; register it to make
    it visible without a capability, to shorten its runs or to check its args.

    Attributes:
        name: The intent name.
        scopes: The scopes where it is accepted without a capability, or
            `"*"` for every scope. Ignored when `needs_capability` is True.
        needs_capability: True when only a listed capability makes it visible
            (§2.9 rule 5).
        max_seconds: The duration of its turns when the request names none;
            it also shortens a longer one the request names.
        check_args: Whether its `args` are valid; a refusal answers
            `422 invalid_args`. None accepts any.
    """

    name: str
    scopes: Collection[str] | Literal["*"] = "*"
    needs_capability: bool = False
    max_seconds: int | None = None
    check_args: Callable[[JsonObject], bool] | None = None

    def __post_init__(self) -> None:
        """Refuse one scope written as a string, which `in` reads by substring.

        Raises:
            TypeError: `scopes` is a string other than `"*"`.
        """
        if isinstance(self.scopes, str) and self.scopes != "*":
            raise TypeError('scopes is a collection of scopes, or "*"')


@dataclass(frozen=True)
class CardKind:
    """A kind of card a user can answer (§6).

    Attributes:
        kind: The card kind.
        actions: The actions of its cards.
        check_args: Whether an answer's `(action, args)` is valid; a refusal
            answers `422 invalid_args`. None accepts any.
        summarize: The one-line summary of an answer, from the chosen action
            and the `args`; None writes no summary.
    """

    kind: str
    actions: Sequence[CardAction] = field(default_factory=tuple[CardAction, ...])
    check_args: Callable[[str, JsonObject], bool] | None = None
    summarize: Callable[[CardAction, JsonObject], str | None] | None = None
