"""A fictional source used to exercise the contract. Not a real platform."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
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

FAKE_MANIFEST = SourceManifest(
    key="fakeboard",
    display_name="Fake Board",
    access_method=AccessMethod.OFFICIAL_API,
    discovery=AutomationLevel.AUTOMATED,
    application=AutomationLevel.HUMAN_ASSISTED,
    terms_url="https://fakeboard.invalid/terms",
    terms_reviewed_on=date(2026, 10, 5),
    required_secrets=frozenset({"fakeboard/api_key"}),
)


class FakeHttp:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        self.calls.append((url, dict(params or {})))
        return self.payload

    def get_text(self, url: str, params: Mapping[str, str] | None = None) -> str:
        raise NotImplementedError


class FakeBoardSource:
    def __init__(self, base_url: str = "https://fakeboard.invalid/api") -> None:
        self.base_url = base_url

    @property
    def manifest(self) -> SourceManifest:
        return FAKE_MANIFEST

    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]:
        key = ctx.credentials.get("fakeboard/api_key")
        data = ctx.http.get_json(
            f"{self.base_url}/jobs", {"key": key, "q": " ".join(query.keywords)}
        )
        for item in data["jobs"][: query.max_results]:
            yield RawListing(
                source=self.manifest.key,
                source_job_id=str(item["id"]),
                payload=item,
                fetched_at=ctx.clock.now(),
                url=item["url"],
            )

    def normalize(self, raw: RawListing) -> JobDraft:
        p = raw.payload
        return JobDraft(
            source=self.manifest.key,
            source_job_id=raw.source_job_id,
            company=p["company"],
            title=p["title"],
            job_url=p["url"],
            location=p.get("location"),
            skills=tuple(p.get("skills", ())),
        )

    def health_check(self, ctx: SourceContext) -> HealthStatus:
        try:
            ctx.credentials.get("fakeboard/api_key")
        except SecretNotConfigured as exc:
            return HealthStatus(
                source=self.manifest.key,
                state=HealthState.NOT_CONFIGURED,
                detail=str(exc),
                checked_at=ctx.clock.now(),
            )
        return HealthStatus(
            source=self.manifest.key, state=HealthState.OK, checked_at=ctx.clock.now()
        )


SAMPLE_PAYLOAD = {
    "jobs": [
        {
            "id": 1,
            "company": "Acme",
            "title": "Software Engineer",
            "url": "https://fakeboard.invalid/jobs/1",
            "location": "Bengaluru",
            "skills": ["Python"],
        },
        {
            "id": 2,
            "company": "Beta",
            "title": "Product Engineer",
            "url": "https://fakeboard.invalid/jobs/2",
        },
    ]
}
