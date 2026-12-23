"""Turn handlers that answer with a model.

`OpenAIChat` needs the `openai` extra: `pip install "tack-kit[openai]"`.
"""

from typing import TYPE_CHECKING, Any

from tack_kit.adapters.fake import FakeModel

if TYPE_CHECKING:
    from tack_kit.adapters.openai import OpenAIChat as OpenAIChat

__all__ = ["FakeModel"]


def __getattr__(name: str) -> Any:
    # Importing the package must not need an extra the app did not install.
    if name == "OpenAIChat":
        try:
            from tack_kit.adapters.openai import OpenAIChat
        except ModuleNotFoundError as error:
            if error.name not in ("openai", "httpx2", "tack_kit.adapters.openai"):
                raise
            raise ModuleNotFoundError(
                'OpenAIChat needs the openai extra: pip install "tack-kit[openai]"',
                name="openai",
            ) from error
        return OpenAIChat
    raise AttributeError(name)
