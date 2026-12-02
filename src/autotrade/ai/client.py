"""Claude Haiku client (OPTIONAL). The `anthropic` SDK is imported lazily, so the application
runs, and every test passes, without it installed. All failures are mapped to two kinds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class AiAuthError(Exception):
    """Key missing/invalid/expired or not permitted: retrying cannot help until the key changes."""


class AiTransientError(Exception):
    """Rate limit, overload, timeout, network, server error, refusal or empty answer."""


@dataclass(frozen=True)
class AiCompletion:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class AiClient(Protocol):
    def complete(self, system: str, user: str) -> AiCompletion: ...


class AnthropicHaiku:
    """Thin wrapper over the official SDK (`pip install autotrade-11[ai]`)."""

    def __init__(self, api_key: str, model: str, max_tokens: int, timeout: float) -> None:
        try:
            import anthropic
        except ImportError as exc:
            raise AiTransientError("the 'anthropic' package is not installed") from exc
        self._anthropic = anthropic
        self._model, self._max_tokens = model, max_tokens
        # The SDK retries 429/5xx/connection errors itself; keep it to one retry so a bad
        # moment costs at most ~2 attempts, never an unbounded stall.
        self._client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=1)

    def complete(self, system: str, user: str) -> AiCompletion:
        a = self._anthropic
        try:
            resp = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "low"},  # cheap and fast; this is a screening aid
            )
        except (a.AuthenticationError, a.PermissionDeniedError) as exc:
            raise AiAuthError(f"{type(exc).__name__}") from exc
        except a.APIError as exc:  # rate limit, overload, timeout, connection, 4xx/5xx
            raise AiTransientError(f"{type(exc).__name__}") from exc
        if resp.stop_reason == "refusal":
            raise AiTransientError("model refused")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise AiTransientError("empty response")
        usage = resp.usage
        return AiCompletion(
            text, getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)
        )
