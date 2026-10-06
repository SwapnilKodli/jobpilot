"""The job-source contract.

A source discovers listings and turns them into ``JobDraft`` objects. That is all it
does. It receives a ``SourceContext`` holding an HTTP client, the secrets *it declared*,
a logger and a clock — no database session, no services — so it has no way to touch
jobs or applications. (tests/architecture enforces that this package never imports
storage or services.)

Every source ships a ``SourceManifest`` describing what the platform permits. If a
platform does not permit automated discovery, the source is ``MANUAL_ONLY`` or
``HUMAN_ASSISTED`` and stops at the point where a person has to act — it never works
around a login wall, CAPTCHA, MFA, rate limit or robots.txt rule.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Protocol, Self, runtime_checkable

import structlog
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from jobpilot.config.models import CompanyEntry
from jobpilot.domain.clock import Clock, ensure_utc
from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.domain.jobs import JobDraft
from jobpilot.security.secrets import ScopedCredentials, validate_secret_name

_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class AutomationLevel(StrEnum):
    """What a platform permits for a given activity."""

    AUTOMATED = "AUTOMATED"  # permitted programmatic access (official API / public feed)
    HUMAN_ASSISTED = "HUMAN_ASSISTED"  # we prepare; a person performs the platform action
    MANUAL_ONLY = "MANUAL_ONLY"  # a person does it entirely; we only record the result


class AccessMethod(StrEnum):
    OFFICIAL_API = "OFFICIAL_API"
    PUBLIC_FEED = "PUBLIC_FEED"
    EMAIL_ALERTS = "EMAIL_ALERTS"  # job-alert emails the platform sends to you
    USER_PROVIDED = "USER_PROVIDED"  # you paste a URL or text


class SourceManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    display_name: str
    access_method: AccessMethod
    discovery: AutomationLevel
    application: AutomationLevel = AutomationLevel.MANUAL_ONLY
    terms_url: HttpUrl | None = None
    terms_reviewed_on: date | None = None
    respects_robots_txt: bool = True
    max_requests_per_second: float = Field(default=1.0, gt=0, le=2)
    required_secrets: frozenset[str] = frozenset()
    notes: str | None = None

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not _KEY.fullmatch(v):
            raise ValueError(f"invalid source key {v!r}")
        return v

    @field_validator("required_secrets")
    @classmethod
    def _secret_names(cls, v: frozenset[str]) -> frozenset[str]:
        for name in v:
            validate_secret_name(name)
        return v

    @model_validator(mode="after")
    def _policy(self) -> Self:
        automated = AutomationLevel.AUTOMATED in (self.discovery, self.application)
        if automated and (self.terms_url is None or self.terms_reviewed_on is None):
            raise ValueError(
                f"{self.key}: AUTOMATED access requires terms_url and terms_reviewed_on "
                "(record that the platform's terms were reviewed and permit it)"
            )
        if self.access_method == AccessMethod.USER_PROVIDED and (
            self.discovery == AutomationLevel.AUTOMATED
        ):
            raise ValueError(f"{self.key}: user-provided sources cannot be AUTOMATED")
        if not self.respects_robots_txt and self.access_method not in {
            AccessMethod.OFFICIAL_API,
            AccessMethod.EMAIL_ALERTS,
            AccessMethod.USER_PROVIDED,
        }:
            raise ValueError(f"{self.key}: sources that fetch pages must respect robots.txt")
        return self


class RawListing(BaseModel):
    """A listing exactly as the source returned it (kept for re-normalization/debugging)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    source_job_id: str = Field(min_length=1)
    payload: dict[str, Any]
    fetched_at: datetime
    url: str | None = None

    @field_validator("fetched_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class HealthState(StrEnum):
    OK = "OK"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_CONFIGURED = "NOT_CONFIGURED"  # e.g. missing API key — not an error, just off
    NEEDS_HUMAN = "NEEDS_HUMAN"  # platform requires a person (login, CAPTCHA, ...)


class HealthStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    state: HealthState
    detail: str | None = None
    checked_at: datetime

    @property
    def ok(self) -> bool:
        return self.state == HealthState.OK


class DiscoveryQuery(BaseModel):
    """What to look for. Built by the orchestrator from a search profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    keywords: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    remote: tuple[RemoteStatus, ...] = ()
    employment_types: tuple[EmploymentType, ...] = ()
    companies: tuple[CompanyEntry, ...] = ()
    posted_within_days: int | None = Field(default=None, ge=1, le=365)
    max_results: int = Field(default=200, ge=1, le=100_000)


@runtime_checkable
class HttpClient(Protocol):
    """Minimal HTTP surface sources may use. The concrete client (Phase 5) enforces the
    rate limit, robots.txt, identifying User-Agent, timeouts and backoff in one place."""

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any: ...

    def get_text(self, url: str, params: Mapping[str, str] | None = None) -> str: ...


Notify = Callable[..., None]  # notify(event, *, level=EventLevel.WARNING, **data)


def _ignore(*_args: Any, **_kwargs: Any) -> None:
    return None


@dataclass(frozen=True, slots=True)
class SourceContext:
    """Everything a source receives. Deliberately has no database or service handle.

    ``notify`` records a run event (e.g. one board of many returned 404) so partial
    problems are visible in `jobpilot runs` without failing the whole source.
    """

    run_id: str
    http: HttpClient
    credentials: ScopedCredentials
    log: structlog.stdlib.BoundLogger
    clock: Clock
    notify: Notify = _ignore


@runtime_checkable
class JobSource(Protocol):
    @property
    def manifest(self) -> SourceManifest: ...

    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]:
        """Yield raw listings. May raise TransientSourceError (retryable),
        HumanActionRequired (stop; a person must act) or SourceError."""
        ...

    def normalize(self, raw: RawListing) -> JobDraft:
        """Pure conversion to the canonical draft. No I/O."""
        ...

    def health_check(self, ctx: SourceContext) -> HealthStatus: ...
