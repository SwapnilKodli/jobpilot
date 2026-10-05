from __future__ import annotations

import pytest
from pydantic import SecretStr

from jobpilot.domain.enums import JobStatus
from jobpilot.security.redaction import REDACTED, Redactor


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "db_password",
        "PASSWD",
        "api_key",
        "X-Api-Key",
        "app_key",
        "adzuna_app_id",
        "Authorization",
        "refresh_token",
        "access_token",
        "token",
        "client_secret",
        "cookie",
        "Set-Cookie",
        "session_id",
        "private_key",
        "sig",
        "mfa_code",
        "otp",
    ],
)
def test_sensitive_keys_are_redacted(fresh_redactor: Redactor, key: str) -> None:
    assert fresh_redactor.redact({key: "anything at all"}) == {key: REDACTED}


@pytest.mark.parametrize(
    "key",
    [
        "input_tokens",
        "output_tokens",
        "max_tokens",
        "passed",
        "bypass_count",
        "footprint",
        "company",
        "title",
        "score",
        "author",
    ],
)
def test_ordinary_keys_are_kept(fresh_redactor: Redactor, key: str) -> None:
    assert fresh_redactor.redact({key: "visible"}) == {key: "visible"}


def test_registered_secret_is_masked_anywhere(fresh_redactor: Redactor) -> None:
    fresh_redactor.register_secret("s3cr3t-value-123")
    out = fresh_redactor.redact(
        {"msg": "calling with s3cr3t-value-123 now", "n": ["x s3cr3t-value-123"]}
    )
    assert out == {"msg": f"calling with {REDACTED} now", "n": [f"x {REDACTED}"]}


def test_tiny_values_are_not_registered(fresh_redactor: Redactor) -> None:
    fresh_redactor.register_secret("ab")
    assert fresh_redactor.redact_text("about tabs") == "about tabs"


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("Authorization: Bearer abcdefghijklmnop.qrs", "abcdefghijklmnop"),
        ("key is sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAA", "sk-ant-api03"),
        ("token ghp_ABCDEFGHIJKLMNOPQRSTUV123", "ghp_ABCDEFGHIJKLMNOPQRSTUV123"),
        ("jwt eyJhbGciOi.eyJzdWIiOiIx.SflKxwRJSM", "eyJhbGciOi.eyJzdWIiOiIx"),
        (
            "GET https://api.adzuna.com/v1/api/jobs/in/search/1?app_id=1234abcd&app_key=deadbeef99&what=python",
            "deadbeef99",
        ),
        ("password=hunter2xyz in config", "hunter2xyz"),
        ("api_key: 'zzzz-yyyy-xxxx'", "zzzz-yyyy-xxxx"),
    ],
)
def test_credential_patterns_in_free_text(fresh_redactor: Redactor, text: str, leak: str) -> None:
    out = fresh_redactor.redact_text(text)
    assert leak not in out
    assert REDACTED in out


def test_url_keeps_non_sensitive_params(fresh_redactor: Redactor) -> None:
    out = fresh_redactor.redact_text("https://x.test/search?app_id=1234abcd&what=python")
    assert "what=python" in out
    assert "1234abcd" not in out


def test_nested_structures_and_types(fresh_redactor: Redactor) -> None:
    payload = {
        "outer": {"headers": {"Authorization": "Basic Zm9vOmJhcg=="}, "count": 3},
        "items": ({"password": "p"}, SecretStr("hidden")),
        "status": JobStatus.SCREENED,
        "raw": b"bytes are opaque",
    }
    out = fresh_redactor.redact(payload)
    assert out["outer"] == {"headers": {"Authorization": REDACTED}, "count": 3}
    assert out["items"] == ({"password": REDACTED}, REDACTED)
    assert out["status"] == "SCREENED"
    assert out["raw"] == REDACTED


def test_input_is_not_mutated(fresh_redactor: Redactor) -> None:
    payload = {"password": "p", "inner": {"token": "t"}}
    fresh_redactor.redact(payload)
    assert payload == {"password": "p", "inner": {"token": "t"}}


def test_unknown_object_repr_is_scrubbed(fresh_redactor: Redactor) -> None:
    fresh_redactor.register_secret("leaky-value-42")

    class Thing:
        def __repr__(self) -> str:
            return "Thing(leaky-value-42)"

    assert fresh_redactor.redact(Thing()) == f"Thing({REDACTED})"
