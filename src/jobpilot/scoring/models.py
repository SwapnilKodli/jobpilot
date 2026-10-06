"""Scoring inputs and outputs. Outputs are machine-readable and JSON-serialisable."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from jobpilot.config.models import CompanyEntry, SearchProfileConfig
from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.domain.jobs import JobDraft, Salary
from jobpilot.pipeline.enrich import extract_skills
from jobpilot.pipeline.normalize import fold, normalize_location_preference, normalize_skills
from jobpilot.profile.models import CandidateProfile, Preferences


class ReasonTag(StrEnum):
    MATCH = "MATCH"
    PARTIAL = "PARTIAL"
    MISMATCH = "MISMATCH"
    PREFERENCE = "PREFERENCE"
    BONUS = "BONUS"
    UNKNOWN = "UNKNOWN"


class Reason(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    points: float
    max_points: float
    tag: ReasonTag
    explanation: str
    data: dict[str, Any] = Field(default_factory=dict)


class Blocker(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: str
    explanation: str
    data: dict[str, Any] = Field(default_factory=dict)


class ScoreResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    score: int = Field(ge=0, le=100)
    blocked: bool
    blockers: tuple[Blocker, ...] = ()
    reasons: tuple[Reason, ...]
    config_hash: str

    def is_high_fit(self, threshold: float) -> bool:
        return not self.blocked and self.score >= threshold

    def reason(self, factor: str) -> Reason:
        for r in self.reasons:
            if r.factor == factor:
                return r
        raise KeyError(factor)


# --------------------------------------------------------------------------- inputs


class ScoringJob(BaseModel):
    """The facts about a job that scoring may look at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    description: str | None = None
    skills: tuple[str, ...] = ()
    skills_extracted: bool = Field(
        default=False, description="Skills came from the description, not a structured list"
    )
    employment_type: EmploymentType = EmploymentType.UNKNOWN
    experience_min_years: float | None = None
    experience_text: str | None = None
    location: str | None = None
    remote_status: RemoteStatus = RemoteStatus.UNKNOWN
    salary: Salary | None = None
    posted_at: datetime | None = None
    graduation_years: tuple[int, ...] = ()
    company_tier: int | None = None
    company_tags: tuple[str, ...] = ()

    @classmethod
    def from_draft(cls, draft: JobDraft, company: CompanyEntry | None = None) -> ScoringJob:
        return cls(
            title=draft.title,
            description=draft.description,
            skills=draft.skills,
            skills_extracted="skills" in draft.source_metadata.get("enriched", ()),
            employment_type=draft.employment_type,
            experience_min_years=draft.experience_min_years,
            experience_text=draft.experience_text,
            location=draft.location,
            remote_status=draft.remote_status,
            salary=draft.salary,
            posted_at=draft.posted_at,
            graduation_years=draft.graduation_years,
            company_tier=company.tier if company else None,
            company_tags=company.tags if company else (),
        )


class CandidateFacts(BaseModel):
    """What scoring knows about the candidate — derived only from the profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    skills: frozenset[str] = frozenset()
    experience_years: float = 0.0
    graduation_year: int | None = None
    salary_currency: str | None = None
    min_annual_salary: float | None = None
    min_monthly_stipend: float | None = None
    preferred_company_tags: frozenset[str] = frozenset()

    @classmethod
    def from_profile(
        cls,
        profile: CandidateProfile,
        as_of: date,
        aliases: dict[str, str] | None = None,
        vocabulary: Sequence[str] = (),
    ) -> CandidateFacts:
        """Skills = what you declared, plus vocabulary terms that appear *inside* your own
        skill phrases ("LLM orchestration" also counts as "llm"). Nothing is implied
        across terms: "PostgreSQL" does not become "sql"."""
        salary = profile.preferences.salary
        declared = profile.all_skills(usable_only=True)
        skills = set(normalize_skills(declared, aliases))
        if vocabulary and declared:
            skills.update(extract_skills(" ; ".join(declared), vocabulary, aliases))
        return cls(
            skills=frozenset(skills),
            experience_years=profile.full_time_experience_years(as_of),
            graduation_year=profile.graduation_year(),
            salary_currency=salary.currency.upper() if salary else None,
            min_annual_salary=salary.min_annual if salary else None,
            min_monthly_stipend=salary.min_monthly_stipend if salary else None,
            preferred_company_tags=frozenset(fold(t) for t in profile.preferences.company_tags),
        )


class SearchCriteria(BaseModel):
    """What this search wants. Search profile values win; empty ones fall back to the
    candidate's general preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    roles: tuple[str, ...] = ()
    include_keywords: tuple[str, ...] = ()
    exclude_keywords: tuple[str, ...] = ()
    locations: tuple[str, ...] = Field(
        default=(), description='ranked: city keys, "country:in", or "remote"'
    )
    remote: tuple[RemoteStatus, ...] = ()
    employment_types: tuple[EmploymentType, ...] = ()
    max_experience_years: float | None = None

    @classmethod
    def build(
        cls, search: SearchProfileConfig | None, preferences: Preferences | None
    ) -> SearchCriteria:
        prefs = preferences or Preferences()
        locations_raw = (search.locations if search else ()) or prefs.locations
        cities = [c for c in (normalize_location_preference(loc) for loc in locations_raw) if c]
        return cls(
            roles=(search.roles if search else ()) or prefs.roles,
            include_keywords=tuple(fold(k) for k in (search.keywords.include if search else ())),
            exclude_keywords=tuple(fold(k) for k in (search.keywords.exclude if search else ())),
            locations=tuple(dict.fromkeys(cities)),
            remote=(search.remote if search else ()) or prefs.remote,
            employment_types=(search.employment_types if search else ()) or prefs.employment_types,
            max_experience_years=search.max_experience_years if search else None,
        )
