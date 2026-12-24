"""Answers with Gemini through Google's Gen AI library."""

from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from contextvars import ContextVar
from typing import Any

import google.auth.exceptions
import httpx2
from google import genai
from google.genai import errors, types

from tack_kit.adapters._shared import (
    alternating,
    ended,
    refused,
    status_error,
    unavailable,
)
from tack_kit.turns import MessageWriter, RunEmitter, TurnError, TurnInput

# Reasons that name a policy, not a fault, so the turn is not retryable.
# `PROMPT_BLOCKED` is this module's own name for a blocked prompt.
_BLOCKED = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "PROHIBITED_CONTENT",
        "BLOCKLIST",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
        "IMAGE_RECITATION",
        "LANGUAGE",
        "MODEL_ARMOR",
        "PROMPT_BLOCKED",
    }
)
_FINISHED = frozenset({"STOP", "MAX_TOKENS"})

_responses: ContextVar[list[httpx2.Response] | None] = ContextVar(
    "tack_kit_gemini_responses", default=None
)


async def _keep(response: httpx2.Response) -> None:
    kept = _responses.get()
    if kept is not None:
        kept.append(response)


class GeminiChat:
    """A turn handler that streams an answer from Gemini.

    The turn's history becomes the request's contents and the instructions
    its system instruction. Model errors end the turn with a `TurnError`, an
    app code in the sense of CONTRACT.md §9.3, whose message is safe to show;
    the provider's own message goes to the server log. The codes are those of
    `OpenAIChat`, plus `model_refused` when Gemini blocks the prompt, or
    blocks the answer for a policy reason such as safety or recitation. An
    answer that ends for any reason but `STOP`, `MAX_TOKENS` or a block is
    `model_stream_ended`.

    The adapter sends its requests through an HTTP client it watches, so that
    a cancelled turn closes the model's stream; the library itself leaves it
    open when the cancel arrives while the answer is being written.

    Args:
        model: The model id, such as `gemini-3.5-flash-lite`.
        api_key: The key. Defaults to `GOOGLE_API_KEY`, else
            `GEMINI_API_KEY`. `GOOGLE_GENAI_USE_ENTERPRISE`, or the older
            `GOOGLE_GENAI_USE_VERTEXAI`, switches the library to Vertex AI and
            its credentials.
        base_url: The API root. Defaults to `GOOGLE_GEMINI_BASE_URL` (on
            Vertex AI, `GOOGLE_VERTEX_BASE_URL`), else Google.
        instructions: A system instruction, or a function of the turn that
            returns one or None.
        options: More `GenerateContentConfig` fields, such as `temperature` or
            `thinking_config`.
        http_client: The HTTP client to send through, such as one that
            carries a proxy; the adapter adds a response hook to it. It keeps
            its connections across event loops, so it serves one loop only.
        timeout_ms: How long to wait on the server, in milliseconds; also
            sent to it as the request's deadline. The library has no limit of
            its own.

    Raises:
        ValueError: No key was given or found; on Vertex AI, neither a
            project nor a key.
    """

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        instructions: str | Callable[[TurnInput], str | None] | None = None,
        options: Mapping[str, Any] | None = None,
        http_client: httpx2.AsyncClient | None = None,
        timeout_ms: int | None = 600_000,
    ) -> None:
        if http_client is None:
            # The library's own client keeps one connection pool per event
            # loop; it takes hooks only when it is built.
            http_options = types.HttpOptions(
                base_url=base_url,
                timeout=timeout_ms,
                async_client_args={"event_hooks": {"response": [_keep]}},
            )
        else:
            if _keep not in http_client.event_hooks["response"]:
                hooks = http_client.event_hooks["response"]
                http_client.event_hooks["response"] = [*hooks, _keep]
            http_options = types.HttpOptions(
                base_url=base_url, timeout=timeout_ms, httpx_async_client=http_client
            )
        self._client = genai.Client(api_key=api_key, http_options=http_options)
        self._model = model
        self._instructions = instructions
        self._options = dict(options or {})

    def _contents(self, turn: TurnInput) -> list[types.Content]:
        return [
            types.Content(
                role="user" if role == "user" else "model",
                parts=[types.Part(text=text)],
            )
            for role, text in alternating(turn.history)
        ]

    async def __call__(self, turn: TurnInput, out: RunEmitter) -> None:
        """Answer one turn.

        Raises:
            TurnError: The model request failed, was blocked or was cut off.
        """
        system = self._instructions
        if callable(system):
            system = system(turn)
        config = types.GenerateContentConfig(
            system_instruction=system or None, **self._options
        )
        kept: list[httpx2.Response] = []
        token = _responses.set(kept)
        finish: str | None = None
        try:
            # Its `contents` type names PIL's image, which is not installed.
            stream = await self._client.aio.models.generate_content_stream(  # pyright: ignore[reportUnknownMemberType]
                model=self._model, contents=self._contents(turn), config=config
            )
            async with AsyncExitStack() as stack:
                message: MessageWriter | None = None
                async for chunk in stream:
                    text, reason = _read(chunk)
                    if text:
                        if message is None:
                            message = await stack.enter_async_context(out.message())
                        await message.write(text)
                    if finish not in _BLOCKED:
                        finish = reason or finish
        except errors.APIError as error:
            raise _turn_error(error) from error
        except google.auth.exceptions.GoogleAuthError as error:
            raise status_error(401) from error
        except (httpx2.HTTPError, OSError) as error:
            # httpx2 lets some transport errors through unwrapped, such as
            # `ssl.SSLError`; `TimeoutError` is one of them as well.
            raise unavailable() from error
        except ValueError as error:
            # Broken JSON in the stream, or a chunk that does not fit its type.
            raise ended() from error
        finally:
            _responses.reset(token)
            for response in kept:
                await response.aclose()
        if finish in _BLOCKED:
            raise refused()
        if finish not in _FINISHED:
            raise ended()


def _read(chunk: types.GenerateContentResponse) -> tuple[str, str | None]:
    feedback = chunk.prompt_feedback
    if feedback is not None and feedback.block_reason is not None:
        return "", "PROMPT_BLOCKED"
    for candidate in chunk.candidates or ():
        # Only candidate 0 is the answer (`candidate_count` > 1 adds others).
        if (candidate.index or 0) != 0:
            continue
        parts = candidate.content.parts if candidate.content is not None else None
        text = "".join(
            part.text for part in parts or () if part.text and not part.thought
        )
        reason = candidate.finish_reason
        return text, None if reason is None else str(getattr(reason, "value", reason))
    return "", None


def _turn_error(error: errors.APIError) -> TurnError:
    if error.code >= 400:
        return status_error(error.code)
    return unavailable()
