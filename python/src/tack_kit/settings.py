"""Server settings, checked once when they are built."""

import re
from typing import Annotated, Any, Final

from pydantic import AfterValidator, ConfigDict, Field
from pydantic.dataclasses import dataclass
from pydantic_core import Url

from tack_kit.contract import Limits
from tack_kit.contract.wire import MAX_SAFE_INTEGER, TURN_SECONDS_MAX

EVENTS_PAGE_DEFAULT: Final = 100
"""The `limit` the events route uses when a request sends none (§2.7)."""

CONVERSATIONS_PAGE_DEFAULT: Final = 20
"""The `limit` the conversation list uses when a request sends none (§2.7)."""

TURN_DEFAULT_SECONDS: Final = 600
"""The default run duration before `turn_max_seconds` lowers it (§2.7).

`Settings.turn_seconds_default` gives the duration in force.
"""

# A misspelt or mistyped setting is refused, never ignored or converted.
_CONFIG: Final = ConfigDict(strict=True, extra="forbid")

# A lowercase scheme and host with an optional port; no wildcard.
_ORIGIN_SHAPE: Final = re.compile(
    r"[a-z][a-z0-9+.-]*://(?:[a-z0-9._-]+|\[[0-9a-f:]+\])(?::[0-9]+)?"
)


def _browser_origin(origin: str) -> str:
    # The entry must be spelled as a browser writes `Origin`, which pydantic's
    # URL type reproduces, apart from the trailing `/` it adds.
    if _ORIGIN_SHAPE.fullmatch(origin) is not None:
        try:
            written = str(Url(origin))
        except ValueError:
            written = ""
        if written.removesuffix("/") == origin:
            return origin
    raise ValueError(
        "a CORS origin must be written as a browser sends it, such as "
        "https://app.example or http://localhost:5173"
    )


@dataclass(frozen=True, kw_only=True, config=_CONFIG)
class Cors:
    """The cross-origin allowlist (CONTRACT.md §7.10).

    Attributes:
        origins: The allowed origins, each written as a browser sends it, for
            example `https://app.example`.
        credentials: Whether browsers may send cookies.

    Raises:
        pydantic.ValidationError: If an origin is not written that way.
    """

    origins: frozenset[Annotated[str, AfterValidator(_browser_origin)]]
    credentials: bool = False


def _capped(default: int) -> Any:
    # May be lowered but never raised (CONTRACT.md §2.7).
    return Field(default=default, ge=1, le=default, kw_only=True)


# Off until the deployer sets one.
_PerCaller = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)] | None

# May also be raised, up to a day (CONTRACT.md §2.7).
_Seconds = Annotated[int, Field(ge=1, le=TURN_SECONDS_MAX)]


@dataclass(frozen=True, kw_only=True, config=_CONFIG)
class Settings:
    """What a server enforces and publishes (CONTRACT.md §2.7).

    A limit with a default may be lowered but never raised, except the run
    durations. A limit of `None` is off.

    Attributes:
        body_max_bytes: Largest request body.
        text_max_chars: Longest turn text, in code points.
        json_max_bytes: Largest `pageContext`, `context` or `args`.
        json_max_depth: Deepest nesting of a request body.
        queued_turns_max: Most queued user turns per conversation.
        events_page_max: Largest `limit` on the events route.
        conversations_page_max: Largest `limit` on the conversation list.
        turn_max_seconds: Longest run; at most 86 400.
        turn_default_seconds: Run duration when no one names one. `None` means
            600, or `turn_max_seconds` when that is lower.
        turn_request_max_seconds: Longest duration a request may name. `None`
            refuses a request that names one (§7.3).
        stream_max_seconds: Longest stream lifetime.
        active_turns_max_per_caller: Most running plus queued user turns.
        conversations_create_per_minute: Most new conversations per caller in
            any 60 seconds.
        streams_max_per_caller: Most open streams per caller.
        lease_ttl_ms: How long a lease lasts without a heartbeat or an append
            (§5.3 rule 11).
        server_runs_max: Most server runs waiting per conversation (§5.1 rule 8).
        delta_merge_ms: How long a handler's text may be held to merge it with
            the text after it. 0 writes every chunk at once.
        history_max_messages: Most messages a handler is given; the latest are
            kept.
        cors: The cross-origin allowlist; `None` serves no CORS headers.

    Raises:
        pydantic.ValidationError: If a value is out of range or not a setting.
    """

    body_max_bytes: int = _capped(65_536)
    text_max_chars: int = _capped(4_000)
    json_max_bytes: int = _capped(16_384)
    json_max_depth: int = _capped(32)
    queued_turns_max: int = _capped(5)
    events_page_max: int = _capped(500)
    conversations_page_max: int = _capped(100)
    turn_max_seconds: _Seconds = Field(default=7_200, kw_only=True)
    turn_default_seconds: _Seconds | None = None
    turn_request_max_seconds: _Seconds | None = None
    stream_max_seconds: int = _capped(300)
    active_turns_max_per_caller: _PerCaller = None
    conversations_create_per_minute: _PerCaller = None
    streams_max_per_caller: _PerCaller = None
    lease_ttl_ms: int = Field(default=30_000, ge=1, kw_only=True)
    server_runs_max: int = Field(default=20, ge=1, kw_only=True)
    delta_merge_ms: int = Field(default=50, ge=0, le=MAX_SAFE_INTEGER, kw_only=True)
    history_max_messages: int = Field(
        default=200, ge=1, le=MAX_SAFE_INTEGER, kw_only=True
    )
    cors: Cors | None = None

    def __post_init__(self) -> None:
        for name in ("turn_default_seconds", "turn_request_max_seconds"):
            value = getattr(self, name)
            if value is not None and value > self.turn_max_seconds:
                raise ValueError(
                    f"{name} must be at most turn_max_seconds, "
                    f"so at most {self.turn_max_seconds}"
                )

    @property
    def events_page_default(self) -> int:
        """The events route's default `limit`, lowered with its maximum."""
        return min(EVENTS_PAGE_DEFAULT, self.events_page_max)

    @property
    def conversations_page_default(self) -> int:
        """The conversation list's default `limit`, lowered with its maximum."""
        return min(CONVERSATIONS_PAGE_DEFAULT, self.conversations_page_max)

    @property
    def turn_seconds_default(self) -> int:
        """The default run duration in force, lowered with `turn_max_seconds`."""
        if self.turn_default_seconds is not None:
            return self.turn_default_seconds
        return min(TURN_DEFAULT_SECONDS, self.turn_max_seconds)

    def limits(self) -> Limits:
        """The limits `GET /health` publishes. A limit that is off has no key."""
        values = {name: getattr(self, name) for name in Limits.model_fields}
        values["turn_default_seconds"] = self.turn_seconds_default
        return Limits.model_validate(values)
