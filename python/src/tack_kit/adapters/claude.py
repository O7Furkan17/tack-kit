"""Answers with Claude through Anthropic's Messages API."""

from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

import anthropic
from anthropic import AsyncAnthropic, omit
from anthropic.types import MessageParam

from tack_kit.adapters._shared import (
    alternating,
    ended,
    refused,
    status_error,
    unavailable,
)
from tack_kit.turns import MessageWriter, RunEmitter, TurnError, TurnInput

if TYPE_CHECKING:
    import httpx2


# `pause_turn`, `tool_use` and `schema_enforcement_failed` leave no answer
# to show as it is.
_FINISHED = frozenset({"end_turn", "max_tokens", "stop_sequence"})

# The status of the HTTP error that has the same `error.type`.
_STATUS = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
}


class ClaudeChat:
    """A turn handler that streams an answer from Claude.

    The turn's history becomes the request's messages and the instructions
    its system prompt. Model errors end the turn with a `TurnError`, an app
    code in the sense of CONTRACT.md §9.3, whose message is safe to show; the
    provider's own message goes to the server log. The codes are those of
    `OpenAIChat`, and `model_refused` when Claude declines to answer
    (`stop_reason` `refusal`). An answer that stops for a reason other than
    `end_turn`, `max_tokens`, `stop_sequence` or a refusal, such as
    `pause_turn`, is `model_stream_ended`. An error the server sends inside
    the stream gets the code of the HTTP error of the same `error.type`.

    Args:
        model: The model id, such as `claude-opus-5-6`.
        client: A client to use; the adapter then ignores `base_url`,
            `api_key` and `http_client`.
        base_url: The API root. Defaults to `ANTHROPIC_BASE_URL`, else the
            credential profile's, else Anthropic.
        api_key: The key. Defaults to the credentials the library finds,
            such as `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or an `ant auth
            login` profile.
        instructions: A system prompt, or a function of the turn that
            returns one or None.
        max_tokens: The most tokens one answer may have; a longer answer is
            cut off there and kept.
        options: More request body fields, such as `output_config` or
            `thinking`.
        http_client: The HTTP client for the default client.

    Raises:
        anthropic.AnthropicError: The default client found no credentials.
    """

    def __init__(
        self,
        model: str,
        *,
        client: AsyncAnthropic | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        instructions: str | Callable[[TurnInput], str | None] | None = None,
        max_tokens: int = 64000,
        options: Mapping[str, Any] | None = None,
        http_client: "httpx2.AsyncClient | None" = None,
    ) -> None:
        if client is None:
            client = AsyncAnthropic(
                api_key=api_key, base_url=base_url, http_client=http_client
            )
            found = (client.api_key, client.auth_token, client.credentials)
            if found == (None, None, None):
                raise anthropic.AnthropicError(
                    "ClaudeChat found no credentials: set ANTHROPIC_API_KEY or "
                    "sign in with `ant auth login`"
                )
        self._client = client
        self._model = model
        self._instructions = instructions
        self._max_tokens = max_tokens
        self._options = dict(options or {})

    def _messages(self, turn: TurnInput) -> list[MessageParam]:
        messages: list[MessageParam] = []
        for role, text in alternating(turn.history):
            if role == "user":
                messages.append({"role": "user", "content": text})
            else:
                messages.append({"role": "assistant", "content": text})
        return messages

    async def __call__(self, turn: TurnInput, out: RunEmitter) -> None:
        """Answer one turn.

        Raises:
            TurnError: The model request failed, was refused or was cut off.
        """
        system = self._instructions
        if callable(system):
            system = system(turn)
        stop: object = None
        try:
            stream = await self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system or omit,
                messages=self._messages(turn),
                stream=True,
                extra_body=self._options or None,
            )
            async with AsyncExitStack() as stack:
                # Leaving the stream closes its connection, also on a cancel
                # inside the loop; otherwise the server keeps generating.
                await stack.enter_async_context(stream)
                message: MessageWriter | None = None
                async for event in stream:
                    text, reason = _read(event)
                    if text:
                        if message is None:
                            message = await stack.enter_async_context(out.message())
                        await message.write(text)
                    if stop != "refusal":
                        stop = reason or stop
        except anthropic.AnthropicError as error:
            raise _turn_error(error) from error
        except ValueError as error:
            # Broken JSON or UTF-8 in the stream, or text that is no string.
            raise ended() from error
        if stop == "refusal":
            raise refused()
        if stop not in _FINISHED:
            raise ended()


def _read(event: object) -> tuple[str, object]:
    # The library does not validate streamed events, so any field may be
    # missing or null. Thinking, tool input and signatures are no answer text.
    delta = getattr(event, "delta", None)
    match getattr(event, "type", None):
        case "content_block_delta" if getattr(delta, "type", None) == "text_delta":
            text = getattr(delta, "text", None)
            if not isinstance(text, str):
                raise ValueError("text_delta without text")
            return text, None
        case "message_delta":
            return "", getattr(delta, "stop_reason", None)
        case _:
            return "", None


def _turn_error(error: anthropic.AnthropicError) -> TurnError:
    match error:
        case anthropic.APIStatusError() if error.status_code < 400:
            # An error event inside a stream that had begun with status 200.
            return status_error(_STATUS.get(error.type or "", 500))
        case anthropic.APIStatusError():
            return status_error(error.status_code)
        case anthropic.APIError():
            return unavailable()
        case anthropic.CredentialsError():
            return status_error(401)
        case _:
            return ended()
