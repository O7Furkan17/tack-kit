"""The route table and how a path finds its route (CONTRACT.md §7.0)."""

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote

_ID: Final = "{id}"
_TURN: Final = "{turnId}"
_CARD: Final = "{cardId}"


@dataclass(frozen=True)
class Route:
    """One method on one path.

    Attributes:
        name: The handler's name.
        method: The HTTP method.
        query: The query parameters the route takes.
    """

    name: str
    method: str
    query: tuple[str, ...] = ()


_PATHS: Final[dict[tuple[str, ...], tuple[Route, ...]]] = {
    ("health",): (Route("health", "GET"),),
    ("capabilities",): (Route("capabilities", "GET", ("scope",)),),
    ("conversations",): (
        Route("list", "GET", ("scope", "archived", "limit", "cursor")),
        Route("create", "POST"),
    ),
    ("conversations", "current"): (
        Route("find_current", "GET", ("scope",)),
        Route("get_or_create_current", "POST"),
    ),
    ("conversations", _ID): (Route("get", "GET"),),
    ("conversations", _ID, "archive"): (Route("archive", "POST"),),
    ("conversations", _ID, "turns"): (Route("submit_text", "POST"),),
    ("conversations", _ID, "intents"): (Route("submit_intent", "POST"),),
    ("conversations", _ID, "events"): (
        Route("events", "GET", ("after", "before", "limit")),
    ),
    ("conversations", _ID, "tail"): (
        Route("tail", "GET", ("turns", "before", "limit")),
    ),
    ("conversations", _ID, "stream"): (Route("stream", "GET", ("after",)),),
    ("conversations", _ID, "turns", _TURN, "cancel"): (Route("cancel", "POST"),),
    ("conversations", _ID, "turns", _TURN, "send-now"): (Route("send_now", "POST"),),
    ("conversations", _ID, "cards", _CARD, "answer"): (Route("answer_card", "POST"),),
}


@dataclass(frozen=True)
class Match:
    """A known path: its routes and the values of its id segments, in order.

    Attributes:
        routes: The path's routes.
        ids: `(placeholder, value)` from left to right.
    """

    routes: tuple[Route, ...]
    ids: tuple[tuple[str, str], ...]

    @property
    def allow(self) -> str:
        """The `Allow` header: the path's methods in the order GET, POST."""
        methods = {route.method for route in self.routes}
        return ", ".join(m for m in ("GET", "POST") if m in methods)

    def route(self, method: str) -> Route | None:
        """The route of a method, or None when the path does not serve it."""
        return next((r for r in self.routes if r.method == method), None)


def _segments(raw_path: str) -> list[str] | None:
    if not raw_path.startswith("/"):
        return None
    parts = raw_path[1:].split("/")
    if any(part == "" for part in parts):
        return None
    try:
        return [unquote(part, errors="strict") for part in parts]
    except UnicodeDecodeError:
        return None


def match(raw_path: str) -> Match | None:
    """Find the routes of a percent-encoded path, or None when it is not known.

    Each segment is decoded on its own, so an encoded slash stays in its segment.
    """
    segments = _segments(raw_path)
    if segments is None:
        return None
    # Literal paths come before the paths with an id in `_PATHS`, so they win.
    for pattern, routes in _PATHS.items():
        if len(pattern) != len(segments):
            continue
        ids: list[tuple[str, str]] = []
        for want, got in zip(pattern, segments, strict=True):
            if want.startswith("{"):
                ids.append((want, got))
            elif want != got:
                break
        else:
            return Match(routes, tuple(ids))
    return None


def strip_root(path: str, root: str) -> str:
    """The path below the mount point.

    A path that does not start with `root` is returned as it is, for servers
    that already strip it. `/apix` under the root `/api` matches no route.
    """
    root = root.rstrip("/")
    if root and path.startswith(root):
        return path[len(root) :] or "/"
    return path


ID_PATTERN: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")
"""The pattern of every id in a path (CONTRACT.md §2.3)."""
