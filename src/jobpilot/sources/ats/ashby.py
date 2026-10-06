"""Ashby public job posting API connector.

API: ``GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true``
Public and unauthenticated; intended for organisations' careers pages. Postings with
``isListed: false`` are meant to be reachable only by direct link, so they are skipped.
Terms review: docs/connectors/ashby.md.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any, Final
from urllib.parse import quote

from jobpilot.config.models import AtsType, CompanyEntry
from jobpilot.domain.enums import EmploymentType, RemoteStatus, SalaryPeriod
from jobpilot.domain.jobs import JobDraft, Salary
from jobpilot.pipeline.text import html_to_text
from jobpilot.sources.ats.common import discover_boards, ok_health, parse_iso, require_list
from jobpilot.sources.base import (
    AccessMethod,
    AutomationLevel,
    DiscoveryQuery,
    HealthStatus,
    RawListing,
    SourceContext,
    SourceManifest,
)

API: Final = "https://api.ashbyhq.com/posting-api/job-board/{board}"

MANIFEST: Final = SourceManifest(
    key="ashby",
    display_name="Ashby",
    access_method=AccessMethod.OFFICIAL_API,
    discovery=AutomationLevel.AUTOMATED,
    application=AutomationLevel.HUMAN_ASSISTED,
    terms_url="https://developers.ashbyhq.com/docs/public-job-posting-api",
    terms_reviewed_on=date(2026, 10, 6),
    respects_robots_txt=True,
    max_requests_per_second=1.0,
    notes="Public posting API; unlisted postings (isListed=false) are skipped.",
)

_EMPLOYMENT: Final = {
    "FullTime": EmploymentType.FULL_TIME,
    "PartTime": EmploymentType.PART_TIME,
    "Intern": EmploymentType.INTERNSHIP,
    "Contract": EmploymentType.CONTRACT,
    "Temporary": EmploymentType.CONTRACT,
}
_WORKPLACE: Final = {
    "Remote": RemoteStatus.REMOTE,
    "Hybrid": RemoteStatus.HYBRID,
    "OnSite": RemoteStatus.ONSITE,
}
_INTERVAL: Final = {
    "1 YEAR": SalaryPeriod.YEAR,
    "1 MONTH": SalaryPeriod.MONTH,
    "1 HOUR": SalaryPeriod.HOUR,
}


def _salary(job: dict[str, Any]) -> Salary | None:
    components = (job.get("compensation") or {}).get("summaryComponents") or []
    for comp in components:
        if not isinstance(comp, dict) or comp.get("compensationType") != "Salary":
            continue
        period = _INTERVAL.get(str(comp.get("interval", "")))
        currency = comp.get("currencyCode")
        low, high = comp.get("minValue"), comp.get("maxValue")
        if period and isinstance(currency, str) and len(currency) == 3 and (low or high):
            return Salary(min_amount=low, max_amount=high, currency=currency, period=period)
    return None


def _remote(job: dict[str, Any]) -> RemoteStatus:
    mode = _WORKPLACE.get(str(job.get("workplaceType") or ""))
    if mode:
        return mode
    return RemoteStatus.REMOTE if job.get("isRemote") is True else RemoteStatus.UNKNOWN


class AshbySource:
    @property
    def manifest(self) -> SourceManifest:
        return MANIFEST

    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]:
        return discover_boards(MANIFEST.key, AtsType.ASHBY, query, ctx, self._board)

    def _board(self, company: CompanyEntry, board: str, ctx: SourceContext) -> Iterator[RawListing]:
        data = ctx.http.get_json(
            API.format(board=quote(board, safe="")), {"includeCompensation": "true"}
        )
        jobs = require_list(data.get("jobs") if isinstance(data, dict) else None, "jobs")
        for job in jobs:
            if not isinstance(job, dict) or not job.get("id"):
                continue
            if job.get("isListed") is False:
                continue  # unlisted: meant for direct links only
            yield RawListing(
                source=MANIFEST.key,
                source_job_id=str(job["id"]),
                payload={"board": board, "company": company.name, "job": job},
                fetched_at=ctx.clock.now(),
                url=job.get("jobUrl"),
            )

    def normalize(self, raw: RawListing) -> JobDraft:
        job: dict[str, Any] = raw.payload["job"]
        locations = [job.get("location")] + [
            s.get("location") for s in job.get("secondaryLocations") or [] if isinstance(s, dict)
        ]
        location = " / ".join(str(loc) for loc in locations if loc) or None
        description = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml"))
        return JobDraft(
            source=MANIFEST.key,
            source_job_id=raw.source_job_id,
            company=raw.payload["company"],
            title=job["title"],
            job_url=job["jobUrl"],
            application_url=job.get("applyUrl") or job["jobUrl"],
            location=location,
            remote_status=_remote(job),
            employment_type=_EMPLOYMENT.get(
                str(job.get("employmentType") or ""), EmploymentType.UNKNOWN
            ),
            salary=_salary(job),
            description=str(description).strip() if description else None,
            posted_at=parse_iso(job.get("publishedAt")),
            source_metadata={
                "board": raw.payload["board"],
                "department": job.get("department"),
                "team": job.get("team"),
                "employment_type": job.get("employmentType"),
            },
        )

    def health_check(self, ctx: SourceContext) -> HealthStatus:
        return ok_health(MANIFEST.key, ctx)
