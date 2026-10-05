"""Pure ranking for the SELECT stage."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class Candidate:
    job_id: str
    score: float
    blocked: bool
    is_canonical: bool
    screened: bool  # job is in SCREENED state (not already shortlisted/dismissed/expired)
    posted_at: datetime | None
    discovered_at: datetime


def eligible(c: Candidate, min_score: float) -> bool:
    return c.screened and c.is_canonical and not c.blocked and c.score >= min_score


def rank(candidates: Iterable[Candidate], min_score: float) -> list[Candidate]:
    """Eligible candidates, best first: score, then most recently posted, then earliest
    discovered, then id — a total order, so the result is deterministic."""
    pool = [c for c in candidates if eligible(c, min_score)]
    return sorted(
        pool,
        key=lambda c: (
            -c.score,
            -(c.posted_at.timestamp() if c.posted_at else float("-inf")),
            c.discovered_at,
            c.job_id,
        ),
    )


def slots(limit: int, pending: int) -> int:
    """How many more jobs this search may shortlist (the limit caps the pending queue)."""
    return max(0, limit - pending)
