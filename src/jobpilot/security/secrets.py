"""Secret providers and least-privilege credential scoping.

Secrets are addressed by name, ``<namespace>/<field>`` (e.g. ``adzuna/app_key``).

* :class:`KeyringSecretProvider` — Windows Credential Manager (or the platform keyring).
  The default and preferred store.
* :class:`EnvSecretProvider` — fallback for CI/headless use. Reads **only**
  ``JOBPILOT_SECRET__<NAMESPACE>__<FIELD>``. It cannot see ``ANTHROPIC_API_KEY`` or any
  other variable, so a tool's own environment can never leak in as an app credential.
* :class:`ScopedCredentials` — what a component actually receives: a view onto the
  provider limited to the names that component declared. Values handed out are registered
  with the redactor so they can never be logged.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Protocol

from pydantic import SecretStr

from jobpilot.domain.errors import (
    SecretAccessDenied,
    SecretBackendError,
    SecretNotConfigured,
)
from jobpilot.security.redaction import REDACTOR, Redactor

KEYRING_SERVICE: Final = "jobpilot"
ENV_PREFIX: Final = "JOBPILOT_SECRET__"
_NAME_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]*/[a-z0-9][a-z0-9_.-]*$")


def validate_secret_name(name: str) -> str:
    if not _NAME_RE.fullmatch(name):
        raise ValueError(
            f"invalid secret name {name!r}: expected '<namespace>/<field>' in lowercase, "
            "e.g. 'adzuna/app_key'"
        )
    return name


def env_var_for(name: str) -> str:
    """``adzuna/app_key`` -> ``JOBPILOT_SECRET__ADZUNA__APP_KEY``."""
    validate_secret_name(name)
    namespace, field = name.split("/", 1)
    return f"{ENV_PREFIX}{_env_part(namespace)}__{_env_part(field)}"


def _env_part(part: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", part.upper())


class SecretProvider(Protocol):
    def get(self, name: str) -> SecretStr | None:
        """Return the secret, or None if this provider has no value for it."""
        ...


class KeyringBackend(Protocol):
    def get_password(self, service_name: str, username: str) -> str | None: ...
    def set_password(self, service_name: str, username: str, password: str) -> None: ...
    def delete_password(self, service_name: str, username: str) -> None: ...


class KeyringSecretProvider:
    """Secrets in the OS credential store, under service ``jobpilot``, username = secret name."""

    def __init__(self, service: str = KEYRING_SERVICE, backend: KeyringBackend | None = None):
        self._service = service
        self._backend = backend

    def _keyring(self) -> KeyringBackend:
        if self._backend is None:
            import keyring  # imported lazily: optional at import time, required at use time

            self._backend = keyring
        return self._backend

    def get(self, name: str) -> SecretStr | None:
        validate_secret_name(name)
        try:
            value = self._keyring().get_password(self._service, name)
        except Exception as exc:  # keyring raises backend-specific types
            raise SecretBackendError(
                f"keyring lookup failed for {name!r}: {type(exc).__name__}"
            ) from None
        return SecretStr(value) if value else None

    def set(self, name: str, value: str) -> None:
        validate_secret_name(name)
        if not value:
            raise ValueError("refusing to store an empty secret")
        self._keyring().set_password(self._service, name, value)

    def delete(self, name: str) -> None:
        validate_secret_name(name)
        self._keyring().delete_password(self._service, name)


class EnvSecretProvider:
    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ if environ is not None else os.environ

    def get(self, name: str) -> SecretStr | None:
        value = self._environ.get(env_var_for(name))
        return SecretStr(value) if value else None


class ChainSecretProvider:
    """First provider with a value wins."""

    def __init__(self, providers: Sequence[SecretProvider]) -> None:
        if not providers:
            raise ValueError("ChainSecretProvider needs at least one provider")
        self._providers = tuple(providers)

    def get(self, name: str) -> SecretStr | None:
        for provider in self._providers:
            value = provider.get(name)
            if value is not None:
                return value
        return None


def default_provider(keyring_service: str = KEYRING_SERVICE) -> SecretProvider:
    return ChainSecretProvider([KeyringSecretProvider(keyring_service), EnvSecretProvider()])


class ScopedCredentials:
    """Read access to exactly the secrets a component declared, and nothing else."""

    __slots__ = ("_allowed", "_provider", "_redactor")

    def __init__(
        self,
        allowed: Iterable[str],
        provider: SecretProvider,
        redactor: Redactor = REDACTOR,
    ) -> None:
        self._allowed = frozenset(validate_secret_name(n) for n in allowed)
        self._provider = provider
        self._redactor = redactor

    @classmethod
    def none(cls) -> ScopedCredentials:
        return cls((), _NullProvider())

    @property
    def names(self) -> frozenset[str]:
        return self._allowed

    def _lookup(self, name: str) -> SecretStr | None:
        if name not in self._allowed:
            raise SecretAccessDenied(
                f"secret {name!r} was not declared by this component "
                f"(declared: {sorted(self._allowed) or 'none'})"
            )
        return self._provider.get(name)

    def is_configured(self, name: str) -> bool:
        return self._lookup(name) is not None

    def get(self, name: str) -> str:
        secret = self._lookup(name)
        if secret is None:
            raise SecretNotConfigured(
                f"secret {name!r} is not configured. Store it in Windows Credential Manager "
                f"(service {KEYRING_SERVICE!r}, username {name!r}) or set {env_var_for(name)}."
            )
        value = secret.get_secret_value()
        self._redactor.register_secret(value)
        return value

    def __repr__(self) -> str:
        return f"ScopedCredentials(names={sorted(self._allowed)})"

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("ScopedCredentials cannot be pickled")


class _NullProvider:
    def get(self, name: str) -> SecretStr | None:
        return None
