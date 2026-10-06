"""Lever Postings API connector.

API: ``GET https://api.lever.co/v0/postings/{site}?mode=json``
Public and unauthenticated for GET; intended for building job sites from published
postings. robots.txt asks for ``Crawl-delay: 1`` — honoured by the HTTP client.
Terms review: docs/connectors/lever.md.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any, Final
from urllib.parse import quote

from jobpilot.config.models import AtsType, CompanyEntry
from jobpilot.domain.enums import RemoteStatus, SalaryPeriod
from jobpilot.domain.jobs import JobDraft, Salary
from jobpilot.pipeline.text import html_to_text
from jobpilot.sources.ats.common import (
    discover_boards,
    employment_from_text,
    from_epoch_ms,
    ok_health,
    require_list,
)
from jobpilot.sources.base import (
    AccessMethod,
    AutomationLevel,
    DiscoveryQuery,
    HealthStatus,
    RawListing,
    SourceContext,
    SourceManifest,
)

API: Final = "https://api.lever.co/v0/postings/{site}"

MANIFEST: Final = SourceManifest(
    key="lever",
    display_name="Lever",
    access_method=AccessMethod.OFFICIAL_API,
    discovery=AutomationLevel.AUTOMATED,
    application=AutomationLevel.HUMAN_ASSISTED,
    terms_url="https://github.com/lever/postings-api",
    terms_reviewed_on=date(2026, 10, 6),
    respects_robots_txt=True,
    max_requests_per_second=1.0,
    notes="Public Postings API; GET needs no key. robots.txt Crawl-delay: 1.",
)

_WORKPLACE: Final = {
    "remote": RemoteStatus.REMOTE,
    "hybrid": RemoteStatus.HYBRID,
    "onsite": RemoteStatus.ONSITE,
    "on-site": RemoteStatus.ONSITE,
}
_INTERVAL: Final = {
    "per-year-salary": SalaryPeriod.YEAR,
    "per-month-salary": SalaryPeriod.MONTH,
    "per-hour-wage": SalaryPeriod.HOUR,
}


def _salary(value: Any) -> Salary | None:
    if not isinstance(value, dict):
        return None
    period = _INTERVAL.get(str(value.get("interval", "")))
    currency = value.get("currency")
    low, high = value.get("min"), value.get("max")
    if period is None or not isinstance(currency, str) or len(currency) != 3:
        return None
    if not isinstance(low, (int, float)) and not isinstance(high, (int, float)):
        return None
    return Salary(min_amount=low, max_amount=high, currency=currency, period=period)


def _description(posting: dict[str, Any]) -> str | None:
    parts: list[str] = []
    if posting.get("descriptionPlain"):
        parts.append(str(posting["descriptionPlain"]).strip())
    for section in posting.get("lists") or []:
        if not isinstance(section, dict):
            continue
        body = html_to_text(section.get("content"))
        heading = section.get("text")
        if body:
            parts.append(f"{heading}\n{body}" if heading else body)
    if posting.get("additionalPlain"):
        parts.append(str(posting["additionalPlain"]).strip())
    text = "\n\n".join(p for p in parts if p)
    return text or None


class LeverSource:
    @property
    def manifest(self) -> SourceManifest:
        return MANIFEST

    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]:
        return discover_boards(MANIFEST.key, AtsType.LEVER, query, ctx, self._board)

    def _board(self, company: CompanyEntry, site: str, ctx: SourceContext) -> Iterator[RawListing]:
        data = ctx.http.get_json(API.format(site=quote(site, safe="")), {"mode": "json"})
        for posting in require_list(data, "postings"):
            if not isinstance(posting, dict) or not posting.get("id"):
                continue
            yield RawListing(
                source=MANIFEST.key,
                source_job_id=str(posting["id"]),
                payload={"site": site, "company": company.name, "posting": posting},
                fetched_at=ctx.clock.now(),
                url=posting.get("hostedUrl"),
            )

    def normalize(self, raw: RawListing) -> JobDraft:
        p: dict[str, Any] = raw.payload["posting"]
        categories: dict[str, Any] = p.get("categories") or {}
        all_locations = [loc for loc in categories.get("allLocations") or [] if loc]
        location = " / ".join(all_locations) or categories.get("location") or None
        return JobDraft(
            source=MANIFEST.key,
            source_job_id=raw.source_job_id,
            company=raw.payload["company"],
            title=p["text"],
            job_url=p["hostedUrl"],
            application_url=p.get("applyUrl") or p["hostedUrl"],
            location=location,
            remote_status=_WORKPLACE.get(
                str(p.get("workplaceType", "")).lower(), RemoteStatus.UNKNOWN
            ),
            employment_type=employment_from_text(categories.get("commitment")),
            salary=_salary(p.get("salaryRange")),
            description=_description(p),
            posted_at=from_epoch_ms(p.get("createdAt")),
            source_metadata={
                "site": raw.payload["site"],
                "team": categories.get("team"),
                "department": categories.get("department"),
                "commitment": categories.get("commitment"),
                "country": p.get("country"),
            },
        )

    def health_check(self, ctx: SourceContext) -> HealthStatus:
        return ok_health(MANIFEST.key, ctx)
