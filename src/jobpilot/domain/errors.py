"""Exception hierarchy. Messages never contain secret values."""

from __future__ import annotations


class JobPilotError(Exception):
    """Base class for all JobPilot errors."""


class ConfigError(JobPilotError):
    """Configuration is missing or invalid."""


class NotFoundError(JobPilotError):
    """A referenced record does not exist."""


class IllegalTransition(JobPilotError):
    """A state change that the state machine does not allow."""


class ActorNotPermitted(JobPilotError):
    """The transition exists, but this actor may not perform it."""


class PreconditionFailed(JobPilotError):
    """A business rule required for the operation does not hold."""


class SecretError(JobPilotError):
    """Base class for secret handling problems."""


class SecretAccessDenied(SecretError):
    """A component asked for a secret it has not declared."""


class SecretNotConfigured(SecretError):
    """A declared secret has no value in any provider."""


class SecretBackendError(SecretError):
    """The secret store itself failed (e.g. no keyring backend)."""


class SourceError(JobPilotError):
    """Base class for job-source failures.

    `retryable` tells the orchestrator whether retrying can help (timeouts, 429, 5xx)
    or not (bad config, parse errors, policy stops).
    """

    retryable: bool = False


class TransientSourceError(SourceError):
    """Timeouts, connection errors, HTTP 429/5xx. ``retry_after`` (seconds) carries a
    server-requested wait (``Retry-After``) for the executor's backoff to honour."""

    retryable = True

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class HumanActionRequired(SourceError):
    """The platform presented a login wall, CAPTCHA, MFA or similar check.

    Sources raise this and stop. JobPilot never attempts to get past such checks.
    """

    retryable = False
