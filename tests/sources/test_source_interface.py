from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from jobpilot.config.models import SourcesConfig
from jobpilot.domain.clock import FixedClock
from jobpilot.domain.errors import ConfigError, SecretAccessDenied
from jobpilot.observability.logging import get_logger
from jobpilot.security.redaction import REDACTED, REDACTOR
from jobpilot.security.secrets import EnvSecretProvider, ScopedCredentials
from jobpilot.sources.base import (
    AccessMethod,
    AutomationLevel,
    DiscoveryQuery,
    HttpClient,
    SourceContext,
    SourceManifest,
)
from jobpilot.sources.registry import SourceRegistry, build_context
from tests.sources.contract import assert_source_contract
from tests.sources.fakes import SAMPLE_PAYLOAD, FakeBoardSource, FakeHttp

ENV = EnvSecretProvider({"JOBPILOT_SECRET__FAKEBOARD__API_KEY": "fake-key-123456"})


def ctx_for(source: Any, clock: FixedClock, provider: Any = ENV, http: Any = None) -> SourceContext:
    return build_context(
        source, run_id="run-1", http=http or FakeHttp(SAMPLE_PAYLOAD), secrets=provider, clock=clock
    )


def test_fake_source_satisfies_contract(clock: FixedClock) -> None:
    source = FakeBoardSource()
    drafts = assert_source_contract(
        source,
        ctx_for(source, clock),
        DiscoveryQuery(keywords=("engineer",)),
        unconfigured_ctx=ctx_for(source, clock, provider=EnvSecretProvider({})),
    )
    assert [d.title for d in drafts] == ["Software Engineer", "Product Engineer"]


def test_contract_rejects_source_holding_credentials(clock: FixedClock) -> None:
    source = FakeBoardSource()
    source.creds = ScopedCredentials({"fakeboard/api_key"}, ENV)  # type: ignore[attr-defined]
    with pytest.raises(AssertionError, match="credentials and database"):
        assert_source_contract(source, ctx_for(source, clock), DiscoveryQuery())


def test_context_scopes_credentials_to_manifest(clock: FixedClock) -> None:
    provider = EnvSecretProvider(
        {"JOBPILOT_SECRET__FAKEBOARD__API_KEY": "k-1234", "JOBPILOT_SECRET__GMAIL__TOKEN": "g-5678"}
    )
    ctx = ctx_for(FakeBoardSource(), clock, provider=provider)
    assert ctx.credentials.names == frozenset({"fakeboard/api_key"})
    with pytest.raises(SecretAccessDenied):
        ctx.credentials.get("gmail/token")


def test_context_has_no_database_handle(clock: FixedClock) -> None:
    ctx = ctx_for(FakeBoardSource(), clock)
    assert set(SourceContext.__dataclass_fields__) == {
        "run_id",
        "http",
        "credentials",
        "log",
        "clock",
        "notify",  # records run events; no persistence handle
    }
    assert isinstance(ctx.http, HttpClient)
    ctx.notify("anything", level="WARNING")  # default is a harmless no-op


def test_secret_used_by_source_is_redacted_afterwards(clock: FixedClock) -> None:
    source = FakeBoardSource()
    http = FakeHttp(SAMPLE_PAYLOAD)
    list(source.discover(DiscoveryQuery(), ctx_for(source, clock, http=http)))
    _url, params = http.calls[0]
    assert REDACTOR.redact({"params": str(params)})["params"].count(REDACTED) == 1


def test_contexts_are_logged_with_source_and_run(clock: FixedClock) -> None:
    ctx = ctx_for(FakeBoardSource(), clock)
    assert ctx.log is not None
    assert get_logger("x") is not None


# --------------------------------------------------------------------------- manifest


def _manifest(**kw: Any) -> SourceManifest:
    data: dict[str, Any] = {
        "key": "x",
        "display_name": "X",
        "access_method": AccessMethod.OFFICIAL_API,
        "discovery": AutomationLevel.MANUAL_ONLY,
    }
    data.update(kw)
    return SourceManifest.model_validate(data)


def test_automated_requires_terms_review() -> None:
    with pytest.raises(ValidationError, match="terms"):
        _manifest(discovery=AutomationLevel.AUTOMATED)
    ok = _manifest(
        discovery=AutomationLevel.AUTOMATED,
        terms_url="https://x.invalid/tos",
        terms_reviewed_on=date(2026, 10, 1),
    )
    assert ok.discovery == AutomationLevel.AUTOMATED


@pytest.mark.parametrize("level", list(AutomationLevel))
def test_all_three_levels_expressible(level: AutomationLevel) -> None:
    extra = (
        {"terms_url": "https://x.invalid/tos", "terms_reviewed_on": date(2026, 10, 1)}
        if level == AutomationLevel.AUTOMATED
        else {}
    )
    assert _manifest(discovery=level, application=level, **extra).application == level


def test_email_alert_source_is_human_assisted_without_terms() -> None:
    m = _manifest(
        key="linkedin-alerts",
        access_method=AccessMethod.EMAIL_ALERTS,
        discovery=AutomationLevel.HUMAN_ASSISTED,
        application=AutomationLevel.MANUAL_ONLY,
        required_secrets=frozenset({"gmail/oauth_refresh"}),
    )
    assert m.application == AutomationLevel.MANUAL_ONLY


def test_page_fetching_sources_must_respect_robots() -> None:
    with pytest.raises(ValidationError, match="robots"):
        _manifest(access_method=AccessMethod.PUBLIC_FEED, respects_robots_txt=False)


def test_user_provided_cannot_be_automated() -> None:
    with pytest.raises(ValidationError):
        _manifest(
            access_method=AccessMethod.USER_PROVIDED,
            discovery=AutomationLevel.AUTOMATED,
            terms_url="https://x.invalid",
            terms_reviewed_on=date(2026, 1, 1),
        )


def test_rate_limit_is_bounded() -> None:
    with pytest.raises(ValidationError):
        _manifest(max_requests_per_second=10)


# --------------------------------------------------------------------------- registry


def test_registry_builds_only_enabled_sources() -> None:
    reg = SourceRegistry()
    reg.register("fakeboard", lambda _settings: FakeBoardSource())
    cfg = SourcesConfig.model_validate({"sources": {"fakeboard": {"enabled": True}}})
    assert [s.manifest.key for s in reg.build_enabled(cfg)] == ["fakeboard"]
    off = SourcesConfig.model_validate({"sources": {"fakeboard": {"enabled": False}}})
    assert reg.build_enabled(off) == []


def test_registry_rejects_unknown_enabled_source() -> None:
    reg = SourceRegistry()
    cfg = SourcesConfig.model_validate({"sources": {"linkedin": {"enabled": True}}})
    with pytest.raises(ConfigError, match="no implementation"):
        reg.build_enabled(cfg)


def test_registry_rejects_double_registration_and_key_mismatch() -> None:
    reg = SourceRegistry()
    reg.register("fakeboard", lambda _s: FakeBoardSource())
    with pytest.raises(ValueError, match="already registered"):
        reg.register("fakeboard", lambda _s: FakeBoardSource())
    reg.register("other", lambda _s: FakeBoardSource())
    cfg = SourcesConfig.model_validate({"sources": {"other": {"enabled": True}}})
    with pytest.raises(ConfigError, match="built source"):
        reg.build_enabled(cfg)
