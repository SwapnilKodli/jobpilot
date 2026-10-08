"""Company research and target scoring (pure).

Research claims are ``EvidenceIn`` objects: a short statement, a kind, a source URL and
when it was observed. Nothing is inferred beyond what the source says. V0 evidence comes
from (1) your stored job postings (hiring signals — the posting is the source), (2) a
company's own website description, and (3) notes you add in data/outreach/research.yaml.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from jobpilot.config.loader import read_yaml
from jobpilot.domain.clock import ensure_utc
from jobpilot.outreach.config import TargetingConfig
from jobpilot.pipeline.normalize import fold, location_countries, normalize_locations
from jobpilot.profile.models import CandidateProfile

EvidenceKind = Literal["hiring", "product", "funding", "news", "problem", "note"]


class EvidenceIn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EvidenceKind
    text: str = Field(min_length=3)
    source_url: str
    source: str
    observed_at: datetime
    job_id: str | None = None

    @field_validator("source_url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.lower().startswith(("https://", "http://")):
            raise ValueError("evidence needs an http(s) source URL")
        return v

    @field_validator("observed_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return ensure_utc(v)


@dataclass(frozen=True, slots=True)
class JobSignal:
    job_id: str
    title: str
    location: str | None
    job_url: str
    last_seen_at: datetime
    score: float | None
    blocked: bool


def hiring_evidence(company: str, jobs: Sequence[JobSignal]) -> list[EvidenceIn]:
    """One evidence row per in-scope posting: '<Company> is hiring a <title> (<location>)'."""
    out = []
    for job in jobs:
        where = f" ({job.location})" if job.location else ""
        out.append(
            EvidenceIn(
                kind="hiring",
                text=f"{company} is hiring a {job.title}{where}",
                source_url=job.job_url,
                source="job_board",
                observed_at=job.last_seen_at,
                job_id=job.job_id,
            )
        )
    return out


def company_terms(
    name: str,
    tags: Sequence[str],
    product: str | None,
    jobs: Sequence[JobSignal],
    notes: Sequence[str],
) -> list[str]:
    return [name, *tags, product or "", *(j.title for j in jobs), *notes]


def proof_overlap(profile: CandidateProfile, terms: Sequence[str]) -> list[str]:
    """Proof-point tags that appear in the company's terms — the 'specific overlap' that
    your own history says gets replies."""
    haystack = " " + " ".join(fold(t) for t in terms if t) + " "
    hits: dict[str, None] = {}
    for point in profile.usable_proof_points():
        if point.form != "action":
            continue
        for tag in point.tags:
            if f" {fold(tag)} " in haystack or f" {fold(tag)}s " in haystack:
                hits.setdefault(tag, None)
    return list(hits)


@dataclass(frozen=True, slots=True)
class TargetScore:
    score: float
    rationale: list[str]


def score_target(
    *,
    name: str,
    tags: Sequence[str],
    jobs: Sequence[JobSignal],
    overlap: Sequence[str],
    evidence: Sequence[EvidenceIn],
    now: datetime,
    config: TargetingConfig,
) -> TargetScore:
    """Transparent 0-100 target score; each point earned is explained."""
    points = 0.0
    why: list[str] = []
    relevant = [j for j in jobs if not j.blocked]
    if relevant:
        points += 20 if len(relevant) == 1 else 30
        why.append(f"+ hiring for {len(relevant)} relevant role(s) (e.g. {relevant[0].title})")
        best = max((j.score or 0) for j in relevant)
        points += round(best / 100 * 20, 1)
        why.append(f"+ best matching job scores {best:.0f}/100")
    elif any(e.kind == "hiring" for e in evidence):
        points += 20
        why.append("+ hiring (sourced research note)")
    elif jobs:
        why.append("- open roles exist but all are blocked for you (seniority/experience/location)")
    specific = sorted({e.kind for e in evidence if e.kind in {"problem", "product", "funding"}})
    if specific:
        points += 10
        why.append(f"+ sourced company signal: {', '.join(specific)}")
    if overlap:
        points += 25
        why.append(f"+ your shipped work overlaps their focus: {', '.join(overlap[:3])}")
    else:
        why.append("- no overlap between your proof points and what they do (yet)")
    if any(fold(t) == "startup" for t in tags):
        points += 10
        why.append("+ startup")
    india = any(
        location_countries(j.location, normalize_locations(j.location)[0]) for j in relevant
    )
    if india:
        points += 10
        why.append("+ hiring in India")
    if any(now - e.observed_at <= timedelta(days=14) for e in evidence):
        points += 5
        why.append("+ fresh signal (last 14 days)")
    if config.require_proof_overlap and not overlap:
        why.append("! outreach needs an overlap (targeting.require_proof_overlap)")
    return TargetScore(min(100.0, points), why)


class CompanyResearchIn(BaseModel):
    """One company you researched yourself (data/outreach/research.yaml)."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    website: str | None = None
    tags: tuple[str, ...] = ()
    product: str | None = None
    evidence: tuple[EvidenceIn, ...] = ()


def load_manual_research(path: Path) -> list[CompanyResearchIn]:
    data = read_yaml(path, required=False)
    return [CompanyResearchIn.model_validate(c) for c in data.get("companies", []) or []]
