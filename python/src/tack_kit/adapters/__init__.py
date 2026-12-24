"""Turn handlers that answer with a model.

Each model adapter needs its extra: `OpenAIChat` the `openai` extra
(`pip install "tack-kit[openai]"`), `ClaudeChat` the `anthropic` extra and
`GeminiChat` the `gemini` extra.
"""

from typing import TYPE_CHECKING, Any

from tack_kit.adapters.fake import FakeModel

if TYPE_CHECKING:
    from tack_kit.adapters.claude import ClaudeChat as ClaudeChat
    from tack_kit.adapters.gemini import GeminiChat as GeminiChat
    from tack_kit.adapters.openai import OpenAIChat as OpenAIChat

__all__ = ["FakeModel"]

# name: (module, extra, the packages the extra brings)
_ADAPTERS = {
    "OpenAIChat": ("openai", "openai", ("openai", "httpx2")),
    "ClaudeChat": ("claude", "anthropic", ("anthropic", "httpx2")),
    "GeminiChat": (
        "gemini",
        "gemini",
        ("google", "google.auth", "google.genai", "httpx2"),
    ),
}


def __getattr__(name: str) -> Any:
    # Importing the package must not need an extra the app did not install.
    if name not in _ADAPTERS:
        raise AttributeError(name)
    module, extra, packages = _ADAPTERS[name]
    path = f"tack_kit.adapters.{module}"
    try:
        imported = __import__(path, fromlist=[name])
    except ModuleNotFoundError as error:
        if error.name not in (*packages, path):
            raise
        raise ModuleNotFoundError(
            f'{name} needs the {extra} extra: pip install "tack-kit[{extra}]"',
            name=extra,
        ) from error
    return getattr(imported, name)
