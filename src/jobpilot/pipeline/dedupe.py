"""Deterministic duplicate detection.

Order of evidence (strongest first):

1. **Source identity** — same ``(source, source_job_id)``: the same listing seen again.
2. **Canonical URL** — same job page after stripping tracking parameters.
3. **Company + title + location** — exact normalized match across different sources.
4. **Fuzzy title** — secondary signal only, across different sources.

Before rules 2-4 apply, *hard conflicts* rule a match out: different seniority level,
different team qualifier, different requisition id, incompatible employment type, or
disjoint known cities. Two listings from the **same source** with different ids are
never merged automatically (companies really do post identical titles for different
teams); at most they are reported as ``POSSIBLE_DUPLICATE`` for a human to look at.

The cost asymmetry is deliberate: a missed duplicate shows you a job twice; a false
merge hides a real opening.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from rapidfuzz import fuzz

from jobpilot.config.settings import DedupeSettings
from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.domain.jobs import JobDraft
from jobpilot.pipeline.normalize import (
    canonicalize_url,
    extract_levels,
    extract_requisition_id,
    extract_team,
    normalize_company_name,
    normalize_locations,
    normalize_title,
)


class DedupeKind(StrEnum):
    NEW = "NEW"
    SAME_LISTING = "SAME_LISTING"
    DUPLICATE = "DUPLICATE"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"


@dataclass(frozen=True, slots=True)
class JobFingerprint:
    source: str
    source_job_id: str
    company_key: str
    title_key: str
    canonical_url: str | None
    levels: frozenset[str]
    team: str | None
    employment_type: EmploymentType
    cities: frozenset[str]
    remote: bool
    requisition_id: str | None
    job_id: str | None = None
    group_id: str | None = None

    def keys_json(self) -> dict[str, Any]:
        """The parts not stored in their own columns, for persistence."""
        return {
            "levels": sorted(self.levels),
            "team": self.team,
            "cities": sorted(self.cities),
            "remote": self.remote,
            "requisition_id": self.requisition_id,
        }


def fingerprint(draft: JobDraft) -> JobFingerprint:
    title_key = normalize_title(draft.title)
    levels = extract_levels(title_key)
    employment = draft.employment_type
    if employment == EmploymentType.UNKNOWN and "intern" in levels:
        employment = EmploymentType.INTERNSHIP
    cities, remote = normalize_locations(draft.location)
    req = draft.requisition_id or extract_requisition_id(draft.title)
    return JobFingerprint(
        source=draft.source,
        source_job_id=draft.source_job_id,
        company_key=normalize_company_name(draft.company),
        title_key=title_key,
        canonical_url=canonicalize_url(draft.job_url),
        levels=levels,
        team=extract_team(draft.title),
        employment_type=employment,
        cities=cities,
        remote=remote or draft.remote_status == RemoteStatus.REMOTE,
        requisition_id=req.upper().replace("-", "") if req else None,
    )


@dataclass(frozen=True, slots=True)
class PossibleDuplicate:
    job_id: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class DedupeDecision:
    kind: DedupeKind
    rule: str
    reasons: tuple[str, ...] = ()
    match: JobFingerprint | None = None
    similarity: float | None = None
    possible: tuple[PossibleDuplicate, ...] = field(default=())

    @property
    def group_id(self) -> str | None:
        """Duplicate group to join (the matched job's group, or the matched job itself)."""
        if self.match is None or self.kind not in {DedupeKind.DUPLICATE, DedupeKind.SAME_LISTING}:
            return None
        return self.match.group_id or self.match.job_id


# Employment types that can describe the same opening on different boards.
_COMPATIBLE_EMPLOYMENT = {
    frozenset({EmploymentType.FULL_TIME, EmploymentType.NEW_GRAD}),
}


def conflicts(a: JobFingerprint, b: JobFingerprint) -> list[str]:
    """Reasons two listings are definitely different openings."""
    out: list[str] = []
    ea, eb = a.employment_type, b.employment_type
    if (
        EmploymentType.UNKNOWN not in (ea, eb)
        and ea != eb
        and frozenset({ea, eb}) not in _COMPATIBLE_EMPLOYMENT
    ):
        out.append(f"employment type {ea} vs {eb}")
    if a.levels != b.levels:
        out.append(
            f"level {sorted(a.levels) or 'unspecified'} vs {sorted(b.levels) or 'unspecified'}"
        )
    if a.team and b.team and a.team != b.team:
        out.append(f"team {a.team!r} vs {b.team!r}")
    if a.requisition_id and b.requisition_id and a.requisition_id != b.requisition_id:
        out.append(f"requisition {a.requisition_id} vs {b.requisition_id}")
    if a.cities and b.cities and not (a.cities & b.cities):
        out.append(f"location {sorted(a.cities)} vs {sorted(b.cities)}")
    return out


def _locations_confirm(a: JobFingerprint, b: JobFingerprint) -> bool:
    """True only when location evidence positively agrees (not merely 'unknown')."""
    if a.cities and b.cities:
        return bool(a.cities & b.cities)
    if not a.cities and not b.cities:
        return a.remote and b.remote
    return False


def _similarity(a: JobFingerprint, b: JobFingerprint) -> float:
    return float(fuzz.token_sort_ratio(a.title_key, b.title_key))


def decide(
    candidate: JobFingerprint,
    existing: Iterable[JobFingerprint],
    settings: DedupeSettings | None = None,
) -> DedupeDecision:
    """Classify `candidate` against already-known listings. Pure function."""
    cfg = settings or DedupeSettings()
    known = list(existing)

    for other in known:
        if other.source == candidate.source and other.source_job_id == candidate.source_job_id:
            return DedupeDecision(
                DedupeKind.SAME_LISTING, "source_id", ("same source and source job id",), other
            )

    best: DedupeDecision | None = None
    possible: list[PossibleDuplicate] = []

    def consider(decision: DedupeDecision) -> None:
        nonlocal best
        rank = {"canonical_url": 3, "company_title_location": 2, "fuzzy_title": 1}
        if best is None or (rank[decision.rule], decision.similarity or 0) > (
            rank[best.rule],
            best.similarity or 0,
        ):
            best = decision

    for other in known:
        if other.company_key != candidate.company_key:
            continue
        if conflicts(candidate, other):
            continue  # definitely a different opening, however similar the text
        similarity = _similarity(candidate, other)

        same_url = (
            candidate.canonical_url is not None and candidate.canonical_url == other.canonical_url
        )
        if same_url:
            consider(
                DedupeDecision(
                    DedupeKind.DUPLICATE,
                    "canonical_url",
                    (f"same canonical URL {candidate.canonical_url}",),
                    other,
                    similarity,
                )
            )
            continue

        if other.source == candidate.source:
            if similarity >= cfg.fuzzy_possible_threshold:
                possible.append(
                    PossibleDuplicate(
                        other.job_id,
                        f"same source, different ids, title similarity {similarity:.0f}",
                    )
                )
            continue

        if candidate.title_key == other.title_key:
            if _locations_confirm(candidate, other):
                consider(
                    DedupeDecision(
                        DedupeKind.DUPLICATE,
                        "company_title_location",
                        ("same company, title and location across sources",),
                        other,
                        100.0,
                    )
                )
            else:
                possible.append(
                    PossibleDuplicate(other.job_id, "same company and title; location unconfirmed")
                )
            continue

        if similarity >= cfg.fuzzy_duplicate_threshold and _locations_confirm(candidate, other):
            consider(
                DedupeDecision(
                    DedupeKind.DUPLICATE,
                    "fuzzy_title",
                    (f"same company and location; title similarity {similarity:.0f}",),
                    other,
                    similarity,
                )
            )
        elif similarity >= cfg.fuzzy_possible_threshold:
            possible.append(PossibleDuplicate(other.job_id, f"title similarity {similarity:.0f}"))

    if best is not None:
        return DedupeDecision(
            best.kind, best.rule, best.reasons, best.match, best.similarity, tuple(possible)
        )
    if possible:
        return DedupeDecision(
            DedupeKind.POSSIBLE_DUPLICATE,
            "possible",
            tuple(p.reason for p in possible),
            possible=tuple(possible),
        )
    return DedupeDecision(DedupeKind.NEW, "no_match")
