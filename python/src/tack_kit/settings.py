"""Server settings, checked once when they are built.

The limits here are the ones `GET /health` publishes (CONTRACT.md §2.7, §7.8):
the server builds what it publishes from the same object it enforces. The
other values are the server's own and are not published.
"""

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

# Closed and strict, as the wire models are: a misspelt setting, a `True` or
# a `"5"` is refused, never ignored or converted.
_CONFIG: Final = ConfigDict(strict=True, extra="forbid")

# What an allowlist entry may hold: a lowercase scheme and host, an optional
# port and nothing after. No entry is a wildcard, so `*` has no place in one.
_ORIGIN_SHAPE: Final = re.compile(
    r"[a-z][a-z0-9+.-]*://(?:[a-z0-9._-]+|\[[0-9a-f:]+\])(?::[0-9]+)?"
)


def _browser_origin(origin: str) -> str:
    # The allowlist is compared with `Origin` as text, and a browser writes
    # `Origin` as the URL standard serializes it. pydantic's URL type follows
    # that standard, so an entry it writes back changed (a default port,
    # `127.1` for `127.0.0.1`, an IPv6 address not in its shortest form) is
    # one no browser sends. The URL type writes a root path after the host for
    # schemes such as `http`, so one trailing `/` is left out of the comparison.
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
        origins: The origins allowed to call the server, each written as a
            browser sends it in `Origin`, for example `https://app.example`.
        credentials: Whether browsers may send cookies with requests.

    Raises:
        pydantic.ValidationError: If an origin is not written as a browser
            sends it, such as `*`, `null`, a URL with a path or a default
            port.
    """

    origins: frozenset[Annotated[str, AfterValidator(_browser_origin)]]
    credentials: bool = False


def _capped(default: int) -> Any:
    # A published limit may be lowered but never raised: raising one is a
    # contract change (CONTRACT.md §2.7).
    return Field(default=default, ge=1, le=default, kw_only=True)


# Off until the deployer sets one; only the wire's integer range bounds it.
_PerCaller = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)] | None

# A run duration in seconds. These may be raised as well as lowered, up to the
# contract's bound (CONTRACT.md §2.7).
_Seconds = Annotated[int, Field(ge=1, le=TURN_SECONDS_MAX)]


@dataclass(frozen=True, kw_only=True, config=_CONFIG)
class Settings:
    """What a server enforces and publishes.

    Each limit with a default may be lowered but never raised. The run
    durations are the exception: `turn_max_seconds` may be raised up to
    86 400 seconds, and `turn_default_seconds` and `turn_request_max_seconds`
    may be set up to `turn_max_seconds`. The per-caller limits and
    `turn_request_max_seconds` are off (`None`) until the deployer turns them
    on.

    Attributes:
        body_max_bytes: Largest request body, in bytes.
        text_max_chars: Longest turn text, in code points.
        json_max_bytes: Largest `pageContext`, `context` or `args`, in bytes.
        json_max_depth: Deepest nesting of a request body.
        queued_turns_max: Most queued user turns per conversation.
        events_page_max: Largest `limit` on the events route.
        conversations_page_max: Largest `limit` on the conversation list.
        turn_max_seconds: Longest duration a run may have, in seconds.
        turn_default_seconds: Duration of a run when neither its request nor
            the app names one; at most `turn_max_seconds`. While it is
            `None`, the duration is 600 seconds, or `turn_max_seconds` when
            that is lower; `turn_seconds_default` gives the one in force.
        turn_request_max_seconds: Longest duration a request may name; at
            most `turn_max_seconds`. While it is `None`, a request that names
            one is refused (CONTRACT.md §7.3).
        stream_max_seconds: Longest stream lifetime, in seconds.
        active_turns_max_per_caller: Most running plus queued user turns per
            caller, across conversations.
        conversations_create_per_minute: Most conversations a caller may
            create in any 60 seconds.
        streams_max_per_caller: Most open streams per caller.
        lease_ttl_ms: How long a run's lease lasts without a heartbeat or an
            append (CONTRACT.md §5.3 rule 11). It is the same for every run,
            so a run whose deadline comes first ends with `turn_timeout` even
            when its worker died.
        server_runs_max: Most server-initiated runs that may wait in one
            conversation (§5.1 rule 8).
        delta_merge_ms: How long a handler's text may wait to be written
            together with the text after it, in milliseconds. A write after
            a quiet window is written at once, and held text reaching
            8 KiB is written without waiting. 0 writes every chunk as it
            comes.
        history_max_messages: Most messages of the conversation a handler
            is given; the latest are kept.
        cors: The cross-origin allowlist, or `None` to serve no CORS headers.

    Raises:
        pydantic.ValidationError: If a value is outside its range or a name
            is not a setting; the error lists every such setting. Also if
            `turn_default_seconds` or `turn_request_max_seconds` is above
            `turn_max_seconds`.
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
        """The limits `GET /health` publishes: the values this object enforces.

        Returns:
            The published limits. A limit that is off has no key.
        """
        values = {name: getattr(self, name) for name in Limits.model_fields}
        values["turn_default_seconds"] = self.turn_seconds_default
        return Limits.model_validate(values)
