"""Answers with any server that speaks OpenAI's Chat Completions API.

That covers OpenAI itself and local servers such as Ollama, vLLM, LM Studio
and llama.cpp through `base_url`.
"""

from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from tack_kit.turns import (
    HistoryItem,
    MessageWriter,
    RunEmitter,
    TurnError,
    TurnInput,
)

if TYPE_CHECKING:
    import httpx2

_LOCAL_KEY = "unused"


class OpenAIChat:
    """A turn handler that streams a Chat Completions answer.

    The turn's history becomes the request's messages, after the instructions.
    Model errors end the turn with a `TurnError`, an app code in the sense of
    CONTRACT.md §9.3, whose message is safe to show; the provider's own
    message goes to the server log. The codes: `model_auth_failed` (401, 403),
    `model_not_found` (404), `model_request_refused` (other 4xx),
    `model_rate_limited` (429), `model_unavailable` (5xx, no connection,
    timeout) and `model_stream_ended` (the answer stopped without a finish
    reason). The last three are retryable.

    Args:
        model: The model name, as the server knows it.
        client: A client to use; the adapter then ignores `base_url`,
            `api_key` and `http_client`.
        base_url: The server's API root, such as `http://localhost:11434/v1`.
            Defaults to `OPENAI_BASE_URL`, else OpenAI.
        api_key: The key. When the `base_url` argument is given, defaults to
            the placeholder `unused`, so `OPENAI_API_KEY` is not sent;
            otherwise to `OPENAI_API_KEY`.
        instructions: A system message, or a function of the turn that
            returns one or None.
        options: More request body fields, such as `temperature`.
        http_client: The HTTP client for the default client.

    Raises:
        openai.OpenAIError: The default client has no key.
    """

    def __init__(
        self,
        model: str,
        *,
        client: AsyncOpenAI | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        instructions: str | Callable[[TurnInput], str | None] | None = None,
        options: Mapping[str, Any] | None = None,
        http_client: "httpx2.AsyncClient | None" = None,
    ) -> None:
        if client is None:
            local = base_url is not None
            client = AsyncOpenAI(
                api_key=_LOCAL_KEY if local and api_key is None else api_key,
                base_url=base_url,
                http_client=http_client,
            )
            if local:
                # The client reads these from the environment for OpenAI.
                client.organization = None
                client.project = None
        self._client = client
        self._model = model
        self._instructions = instructions
        self._options = dict(options or {})

    def _messages(self, turn: TurnInput) -> list[ChatCompletionMessageParam]:
        system = self._instructions
        if callable(system):
            system = system(turn)
        messages: list[ChatCompletionMessageParam] = []
        if system:
            messages.append({"role": "system", "content": system})
        for role, text in _alternating(turn.history):
            if role == "user":
                messages.append({"role": "user", "content": text})
            else:
                messages.append({"role": "assistant", "content": text})
        return messages

    async def __call__(self, turn: TurnInput, out: RunEmitter) -> None:
        """Answer one turn.

        Raises:
            TurnError: The model request failed or the answer was cut off.
        """
        try:
            stream = await self._client.chat.completions.create(
                model=self._model,
                messages=self._messages(turn),
                stream=True,
                extra_body=self._options or None,
            )
            finished = False
            async with AsyncExitStack() as stack:
                # Leaving the stream closes its connection, also on a cancel
                # inside the loop; otherwise the server keeps generating.
                await stack.enter_async_context(stream)
                message: MessageWriter | None = None
                async for chunk in stream:
                    text, finish = _first_choice(chunk)
                    if text:
                        if message is None:
                            message = await stack.enter_async_context(out.message())
                        await message.write(text)
                    finished = finished or finish
        except openai.OpenAIError as error:
            raise _turn_error(error) from error
        except ValueError as error:
            # Broken JSON or UTF-8 in the stream, or content that is no text.
            raise _ended() from error
        if not finished:
            raise _ended()


class _NotTextError(ValueError):
    pass


def _first_choice(chunk: object) -> tuple[str, bool]:
    # The library does not validate streamed chunks, so any field may be
    # missing or null; only choice 0 is the answer (`n` > 1 adds others).
    for choice in getattr(chunk, "choices", None) or ():
        if getattr(choice, "index", None) != 0:
            continue
        content = getattr(getattr(choice, "delta", None), "content", None)
        if content is not None and not isinstance(content, str):
            raise _NotTextError
        return content or "", getattr(choice, "finish_reason", None) is not None
    return "", False


def _alternating(history: tuple[HistoryItem, ...]) -> list[tuple[str, str]]:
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


def _ended() -> TurnError:
    return TurnError(
        "model_stream_ended",
        "The model's answer was cut off. Try again.",
        retryable=True,
    )


def _turn_error(error: openai.OpenAIError) -> TurnError:
    match error:
        case openai.AuthenticationError() | openai.PermissionDeniedError():
            return TurnError(
                "model_auth_failed",
                "The model server refused the credentials.",
                retryable=False,
            )
        case openai.NotFoundError():
            return TurnError(
                "model_not_found",
                "The model is not available on its server.",
                retryable=False,
            )
        case openai.RateLimitError():
            return TurnError(
                "model_rate_limited",
                "The model is busy. Try again shortly.",
                retryable=True,
            )
        case openai.APIStatusError() if error.status_code < 500 and (
            error.status_code not in (408, 409)
        ):
            return TurnError(
                "model_request_refused",
                "The model server refused the request.",
                retryable=False,
            )
        case openai.APIError():
            return TurnError(
                "model_unavailable",
                "The model server is unavailable. Try again.",
                retryable=True,
            )
        case _:
            return _ended()
