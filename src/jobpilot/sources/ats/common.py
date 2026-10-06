"""Shared plumbing for public ATS job-board connectors (Greenhouse, Lever, Ashby).

Each board (one company's public job board) is fetched separately:

* a transient error (timeout, 429, 5xx) is re-raised so the executor retries the source;
* a permanent per-board error (404 = board renamed/removed, bad shape) is reported via
  ``ctx.notify`` and the remaining boards continue;
* if every board fails permanently, the source fails.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

from jobpilot.config.models import AtsType, CompanyEntry
from jobpilot.domain.enums import EmploymentType, EventLevel
from jobpilot.domain.errors import SourceError
from jobpilot.sources.base import (
    DiscoveryQuery,
    HealthState,
    HealthStatus,
    RawListing,
    SourceContext,
)

BoardFetch = Callable[[CompanyEntry, str, SourceContext], Iterator[RawListing]]


def board_targets(query: DiscoveryQuery, ats: AtsType) -> list[tuple[CompanyEntry, str]]:
    return [(c, b.board) for c in query.companies for b in c.boards if b.ats == ats]


def discover_boards(
    source_key: str, ats: AtsType, query: DiscoveryQuery, ctx: SourceContext, fetch: BoardFetch
) -> Iterator[RawListing]:
    targets = board_targets(query, ats)
    if not targets:
        ctx.notify(
            "source.no_targets",
            level=EventLevel.WARNING,
            source=source_key,
            message=f"no {ats.value} boards in config/sources.yaml for this search",
        )
        return
    failed: list[str] = []
    for company, board in targets:
        try:
            yield from fetch(company, board, ctx)
        except SourceError as exc:
            if exc.retryable:
                raise
            failed.append(board)
            ctx.notify(
                "source.board.failed",
                level=EventLevel.WARNING,
                source=source_key,
                board=board,
                company=company.name,
                error_type=type(exc).__name__,
                message=str(exc),
            )
    if len(failed) == len(targets):
        raise SourceError(f"all {len(targets)} {ats.value} boards failed: {', '.join(failed)}")


def ok_health(source_key: str, ctx: SourceContext) -> HealthStatus:
    """Public, unauthenticated APIs: nothing to configure."""
    return HealthStatus(source=source_key, state=HealthState.OK, checked_at=ctx.clock.now())


def require_list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise SourceError(f"unexpected response shape: {what} is not a list")
    return value


def parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def from_epoch_ms(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value / 1000, UTC)
    return None


_EMPLOYMENT_RULES: list[tuple[re.Pattern[str], EmploymentType]] = [
    (re.compile(r"(?i)intern|trainee|apprentice"), EmploymentType.INTERNSHIP),
    (re.compile(r"(?i)new ?grad|graduate"), EmploymentType.NEW_GRAD),
    (re.compile(r"(?i)part[- ]?time"), EmploymentType.PART_TIME),
    (re.compile(r"(?i)contract|freelance|temporary|temp\b|fixed[- ]term"), EmploymentType.CONTRACT),
    (re.compile(r"(?i)full[- ]?time|permanent|regular"), EmploymentType.FULL_TIME),
]


def employment_from_text(value: Any) -> EmploymentType:
    """Map a free-text employment label ("Full Time Employee", "Trainee") conservatively."""
    if not isinstance(value, str) or not value.strip():
        return EmploymentType.UNKNOWN
    for pattern, kind in _EMPLOYMENT_RULES:
        if pattern.search(value):
            return kind
    return EmploymentType.UNKNOWN


def clean_requisition(value: Any) -> str | None:
    """Keep only identifier-looking requisition ids ("R-1234"), not prose ("See Opening ID")."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,40}", value.strip()):
        return value.strip()
    return None


def names(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    return [str(i["name"]) for i in items if isinstance(i, dict) and i.get("name")]
