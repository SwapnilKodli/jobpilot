"""The only door to a language model.

Nothing in JobPilot imports an LLM SDK directly. Features that use an LLM take an
``LLMClient`` and must have a deterministic fallback for ``LLMUnavailable`` — the
default client is ``DisabledLLM``, so the system works without any API key.

When the Anthropic adapter is added, it will read its key from the secret
``anthropic/api_key`` (keyring), never from ``ANTHROPIC_API_KEY`` or any other
environment variable belonging to development tools.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from jobpilot.domain.errors import JobPilotError


class LLMUnavailable(JobPilotError):
    """No LLM is configured, or the budget is exhausted. Callers fall back to templates."""


class LLMClient(Protocol):
    @property
    def available(self) -> bool: ...

    def structured[T: BaseModel](self, purpose: str, system: str, user: str, schema: type[T]) -> T:
        """Return a response validated against `schema`. Raises LLMUnavailable."""
        ...


class DisabledLLM:
    """Default client: always unavailable."""

    @property
    def available(self) -> bool:
        return False

    def structured[T: BaseModel](self, purpose: str, system: str, user: str, schema: type[T]) -> T:
        raise LLMUnavailable(f"LLM disabled; '{purpose}' must use its deterministic fallback")
