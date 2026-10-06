"""Greenhouse Job Board API connector (reference implementation).

API: ``GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true``
Public and unauthenticated for GET; intended for companies' own careers pages and other
job-listing consumers. Terms review: docs/connectors/greenhouse.md.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any, Final
from urllib.parse import quote

from jobpilot.config.models import AtsType, CompanyEntry
from jobpilot.domain.jobs import JobDraft
from jobpilot.pipeline.text import html_to_text
from jobpilot.sources.ats.common import (
    clean_requisition,
    discover_boards,
    names,
    ok_health,
    parse_iso,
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

API: Final = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"

MANIFEST: Final = SourceManifest(
    key="greenhouse",
    display_name="Greenhouse",
    access_method=AccessMethod.OFFICIAL_API,
    discovery=AutomationLevel.AUTOMATED,
    application=AutomationLevel.HUMAN_ASSISTED,
    terms_url="https://docs.greenhouse.io/job-board.html",
    terms_reviewed_on=date(2026, 10, 6),
    respects_robots_txt=True,
    max_requests_per_second=1.0,
    notes=(
        "Public Job Board API; GET needs no authentication. Applying is done by you on the "
        "company's page (the application POST endpoint requires the employer's key)."
    ),
)


class GreenhouseSource:
    @property
    def manifest(self) -> SourceManifest:
        return MANIFEST

    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]:
        return discover_boards(MANIFEST.key, AtsType.GREENHOUSE, query, ctx, self._board)

    def _board(self, company: CompanyEntry, board: str, ctx: SourceContext) -> Iterator[RawListing]:
        data = ctx.http.get_json(API.format(board=quote(board, safe="")), {"content": "true"})
        jobs = require_list(data.get("jobs") if isinstance(data, dict) else None, "jobs")
        for job in jobs:
            if not isinstance(job, dict) or not job.get("id"):
                continue
            yield RawListing(
                source=MANIFEST.key,
                source_job_id=str(job["id"]),
                payload={"board": board, "company": company.name, "job": job},
                fetched_at=ctx.clock.now(),
                url=job.get("absolute_url"),
            )

    def normalize(self, raw: RawListing) -> JobDraft:
        job: dict[str, Any] = raw.payload["job"]
        location = (job.get("location") or {}).get("name")
        return JobDraft(
            source=MANIFEST.key,
            source_job_id=raw.source_job_id,
            # The configured name, not `company_name`: that is the board's display name
            # ("Rubrik Job Board"), which would also split dedupe keys.
            company=raw.payload["company"],
            title=job["title"],
            job_url=job["absolute_url"],
            application_url=job["absolute_url"],
            location=location or None,
            description=html_to_text(job.get("content"), unescape_first=True),
            requisition_id=clean_requisition(job.get("requisition_id")),
            posted_at=parse_iso(job.get("first_published")) or parse_iso(job.get("updated_at")),
            source_metadata={
                "board": raw.payload["board"],
                "board_name": job.get("company_name"),
                "departments": names(job.get("departments")),
                "offices": names(job.get("offices")),
                "internal_job_id": job.get("internal_job_id"),
                "updated_at": job.get("updated_at"),
            },
        )

    def health_check(self, ctx: SourceContext) -> HealthStatus:
        return ok_health(MANIFEST.key, ctx)
