"""Scripted fictional sources for orchestrator tests. Not real platforms."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import date
from typing import Any

from jobpilot.domain.errors import SecretNotConfigured
from jobpilot.domain.jobs import JobDraft
from jobpilot.sources.base import (
    AccessMethod,
    AutomationLevel,
    DiscoveryQuery,
    HealthState,
    HealthStatus,
    RawListing,
    SourceContext,
    SourceManifest,
)


def listing(
    jid: str | int,
    title: str = "Software Engineer",
    company: str = "Acme",
    location: str | None = "Bengaluru, India",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": str(jid),
        "title": title,
        "company": company,
        "location": location,
        "url": f"https://jobs.example.invalid/{company.lower()}/{jid}",
        **extra,
    }


class ScriptedSource:
    """Yields `listings`; each attempt first pops the next entry of `failures`
    (an exception to raise, or None to succeed). Optional delay simulates a hang."""

    def __init__(
        self,
        key: str,
        listings: list[dict[str, Any]] | None = None,
        *,
        failures: list[BaseException | None] | None = None,
        delay_seconds: float = 0.0,
        health: HealthState = HealthState.OK,
        secret: str | None = None,
        break_normalize: set[str] | None = None,
    ) -> None:
        self._manifest = SourceManifest(
            key=key,
            display_name=key.title(),
            access_method=AccessMethod.OFFICIAL_API,
            discovery=AutomationLevel.AUTOMATED,
            terms_url="https://terms.example.invalid",
            terms_reviewed_on=date(2026, 10, 1),
            required_secrets=frozenset({secret}) if secret else frozenset(),
        )
        self.listings = listings or []
        self.failures = list(failures or [])
        self.delay_seconds = delay_seconds
        self.health = health
        self.secret = secret
        self.break_normalize = break_normalize or set()
        self.attempts = 0
        self.queries: list[DiscoveryQuery] = []

    @property
    def manifest(self) -> SourceManifest:
        return self._manifest

    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]:
        self.attempts += 1
        self.queries.append(query)
        if self.secret:
            ctx.credentials.get(self.secret)
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        for item in self.listings:
            yield RawListing(
                source=self.manifest.key,
                source_job_id=item["id"],
                payload=item,
                fetched_at=ctx.clock.now(),
                url=item["url"],
            )

    def normalize(self, raw: RawListing) -> JobDraft:
        if raw.source_job_id in self.break_normalize:
            raise KeyError("company")
        p = raw.payload
        extra = {
            k: v for k, v in p.items() if k not in {"id", "title", "company", "location", "url"}
        }
        return JobDraft(
            source=self.manifest.key,
            source_job_id=raw.source_job_id,
            company=p["company"],
            title=p["title"],
            job_url=p["url"],
            location=p.get("location"),
            **extra,
        )

    def health_check(self, ctx: SourceContext) -> HealthStatus:
        if self.secret:
            try:
                ctx.credentials.get(self.secret)
            except SecretNotConfigured:
                return HealthStatus(
                    source=self.manifest.key,
                    state=HealthState.NOT_CONFIGURED,
                    detail=f"missing secret {self.secret}",
                    checked_at=ctx.clock.now(),
                )
        return HealthStatus(source=self.manifest.key, state=self.health, checked_at=ctx.clock.now())
