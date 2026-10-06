"""Scoring configuration (``config/scoring.yaml``). Changing it changes ``config_hash``,
which is stored with every score so old and new scores are never silently mixed."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobpilot.config.hashing import model_hash
from jobpilot.pipeline.normalize import fold


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactorWeights(_Model):
    role_fit: float = Field(default=20, ge=0)
    skill_match: float = Field(default=25, ge=0)
    experience: float = Field(default=15, ge=0)
    employment_type: float = Field(default=10, ge=0)
    location: float = Field(default=10, ge=0)
    work_mode: float = Field(default=5, ge=0)
    education: float = Field(default=5, ge=0)
    salary: float = Field(default=3, ge=0)
    company: float = Field(default=4, ge=0)
    recency: float = Field(default=3, ge=0)

    @model_validator(mode="after")
    def _positive_total(self) -> Self:
        if sum(self.model_dump().values()) <= 0:
            raise ValueError("at least one factor weight must be positive")
        return self


class BlockerRules(_Model):
    """A blocker never hides a job; it marks it `blocked` so it is not auto-shortlisted."""

    max_years_over_candidate: float | None = Field(default=2.0, ge=0)
    employment_type_mismatch: bool = True
    excluded_title_keywords: bool = True
    disallowed_title_levels: tuple[str, ...] = Field(
        default=(),
        description="Seniority markers (senior, staff, lead, l3...) that mean 'not a realistic "
        "match' regardless of keywords",
    )
    graduation_year_mismatch: bool = False
    location_mismatch: bool = Field(
        default=False,
        description="Block jobs whose stated location matches none of your location "
        "preferences (incl. remote roles restricted to other countries)",
    )


class ExperienceRules(_Model):
    full_credit_gap_years: float = Field(default=0.0, ge=0)
    zero_credit_gap_years: float = Field(default=3.0, gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.zero_credit_gap_years <= self.full_credit_gap_years:
            raise ValueError("zero_credit_gap_years must exceed full_credit_gap_years")
        return self


class RecencyRules(_Model):
    full_credit_days: int = Field(default=7, ge=0)
    zero_credit_days: int = Field(default=45, gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.zero_credit_days <= self.full_credit_days:
            raise ValueError("zero_credit_days must exceed full_credit_days")
        return self


class LocationRules(_Model):
    rank_decay: float = Field(default=0.15, ge=0, le=1, description="Lost per preference rank")
    min_preferred_fraction: float = Field(default=0.4, ge=0, le=1)


class ScoringConfig(_Model):
    version: int = 1
    weights: FactorWeights = FactorWeights()
    neutral_fraction: float = Field(
        default=0.5, ge=0, le=1, description="Credit given when the job doesn't state a value"
    )
    high_fit_threshold: float = Field(default=70, ge=0, le=100)
    blockers: BlockerRules = BlockerRules()
    experience: ExperienceRules = ExperienceRules()
    recency: RecencyRules = RecencyRules()
    location: LocationRules = LocationRules()
    skill_aliases: dict[str, str] = Field(default_factory=dict)
    skill_vocabulary: tuple[str, ...] = Field(
        default=(),
        description="Skills recognised when extracting from free-text descriptions",
    )
    role_synonyms: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    @field_validator("skill_aliases")
    @classmethod
    def _fold_aliases(cls, v: dict[str, str]) -> dict[str, str]:
        return {fold(k): fold(val) for k, val in v.items()}

    @field_validator("skill_vocabulary")
    @classmethod
    def _fold_vocabulary(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(fold(s) for s in v if s.strip()))

    @field_validator("role_synonyms")
    @classmethod
    def _fold_synonyms(cls, v: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        return {k: tuple(fold(s) for s in syns) for k, syns in v.items()}

    @property
    def config_hash(self) -> str:
        return model_hash(self)
