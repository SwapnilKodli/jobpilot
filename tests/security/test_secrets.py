from __future__ import annotations

import pickle

import pytest

from jobpilot.domain.errors import SecretAccessDenied, SecretBackendError, SecretNotConfigured
from jobpilot.security.redaction import REDACTED, Redactor
from jobpilot.security.secrets import (
    ChainSecretProvider,
    EnvSecretProvider,
    KeyringSecretProvider,
    ScopedCredentials,
    env_var_for,
    validate_secret_name,
)


class FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str) -> str | None:
        return self.store.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.store[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        del self.store[(service_name, username)]


class BrokenKeyring(FakeKeyring):
    def get_password(self, service_name: str, username: str) -> str | None:
        raise RuntimeError("no backend: value-should-not-appear")


@pytest.mark.parametrize("name", ["adzuna/app_key", "anthropic/api_key", "gmail/oauth-refresh.v1"])
def test_valid_names(name: str) -> None:
    assert validate_secret_name(name) == name


@pytest.mark.parametrize("name", ["", "ADZUNA/key", "adzuna", "adzuna/", "/key", "a/b/c d", "../x"])
def test_invalid_names(name: str) -> None:
    with pytest.raises(ValueError, match="invalid secret name"):
        validate_secret_name(name)


def test_env_var_mapping() -> None:
    assert env_var_for("adzuna/app_key") == "JOBPILOT_SECRET__ADZUNA__APP_KEY"
    assert env_var_for("gmail/oauth-refresh.v1") == "JOBPILOT_SECRET__GMAIL__OAUTH_REFRESH_V1"


def test_env_provider_never_reads_tool_credentials() -> None:
    environ = {
        "ANTHROPIC_API_KEY": "sk-ant-from-claude-code",
        "ANTHROPIC_BASE_URL": "https://example.invalid",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
    }
    provider = EnvSecretProvider(environ)
    assert provider.get("anthropic/api_key") is None


def test_env_provider_reads_prefixed_variable() -> None:
    provider = EnvSecretProvider({"JOBPILOT_SECRET__ANTHROPIC__API_KEY": "mine"})
    secret = provider.get("anthropic/api_key")
    assert secret is not None
    assert secret.get_secret_value() == "mine"


def test_keyring_roundtrip() -> None:
    backend = FakeKeyring()
    provider = KeyringSecretProvider(backend=backend)
    assert provider.get("adzuna/app_key") is None
    provider.set("adzuna/app_key", "value-1")
    assert backend.store == {("jobpilot", "adzuna/app_key"): "value-1"}
    got = provider.get("adzuna/app_key")
    assert got is not None
    assert got.get_secret_value() == "value-1"
    provider.delete("adzuna/app_key")
    assert provider.get("adzuna/app_key") is None


def test_keyring_rejects_empty_value() -> None:
    with pytest.raises(ValueError, match="empty"):
        KeyringSecretProvider(backend=FakeKeyring()).set("adzuna/app_key", "")


def test_keyring_backend_error_does_not_echo_message() -> None:
    provider = KeyringSecretProvider(backend=BrokenKeyring())
    with pytest.raises(SecretBackendError) as info:
        provider.get("adzuna/app_key")
    assert "value-should-not-appear" not in str(info.value)


def test_chain_first_hit_wins() -> None:
    kr = FakeKeyring()
    kr.set_password("jobpilot", "adzuna/app_key", "from-keyring")
    chain = ChainSecretProvider(
        [
            KeyringSecretProvider(backend=kr),
            EnvSecretProvider({"JOBPILOT_SECRET__ADZUNA__APP_KEY": "from-env"}),
        ]
    )
    got = chain.get("adzuna/app_key")
    assert got is not None
    assert got.get_secret_value() == "from-keyring"
    fallback = chain.get("adzuna/app_id")
    assert fallback is None


def _scoped(allowed: list[str], redactor: Redactor) -> ScopedCredentials:
    provider = EnvSecretProvider(
        {
            "JOBPILOT_SECRET__ADZUNA__APP_KEY": "adzuna-key-value",
            "JOBPILOT_SECRET__GMAIL__TOKEN": "gmail-token-value",
        }
    )
    return ScopedCredentials(allowed, provider, redactor)


def test_scoped_credentials_only_expose_declared_names(fresh_redactor: Redactor) -> None:
    creds = _scoped(["adzuna/app_key", "adzuna/app_id"], fresh_redactor)
    assert creds.get("adzuna/app_key") == "adzuna-key-value"
    with pytest.raises(SecretAccessDenied):
        creds.get("gmail/token")
    with pytest.raises(SecretNotConfigured, match="JOBPILOT_SECRET__ADZUNA__APP_ID"):
        creds.get("adzuna/app_id")
    assert creds.is_configured("adzuna/app_key")
    assert not creds.is_configured("adzuna/app_id")


def test_handed_out_values_are_registered_for_redaction(fresh_redactor: Redactor) -> None:
    creds = _scoped(["adzuna/app_key"], fresh_redactor)
    value = creds.get("adzuna/app_key")
    assert fresh_redactor.redact_text(f"url?q={value}") == f"url?q={REDACTED}"


def test_scoped_credentials_repr_and_pickle(fresh_redactor: Redactor) -> None:
    creds = _scoped(["adzuna/app_key"], fresh_redactor)
    creds.get("adzuna/app_key")
    assert "adzuna-key-value" not in repr(creds)
    with pytest.raises(TypeError):
        pickle.dumps(creds)


def test_none_scope_has_nothing() -> None:
    creds = ScopedCredentials.none()
    assert creds.names == frozenset()
    with pytest.raises(SecretAccessDenied):
        creds.get("adzuna/app_key")
