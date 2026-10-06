"""Pipeline funnel metrics: structured data stored on each run.

Formatting for humans lives in ``jobpilot.orchestrator.summary``; this module only
defines and checks the numbers.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from jobpilot.domain.enums import SourceOutcome

_FAILED = frozenset({SourceOutcome.FAILED, SourceOutcome.TIMED_OUT, SourceOutcome.NEEDS_HUMAN})


class SourceRunMetrics(BaseModel):
    """What happened to one source within a run."""

    model_config = ConfigDict(extra="forbid")

    source: str
    display_name: str | None = None
    outcome: SourceOutcome = SourceOutcome.SUCCEEDED
    skip_reason: str | None = None
    attempts: int = Field(default=0, ge=0)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_seconds: float = Field(default=0.0, ge=0)
    listings_discovered: int = Field(default=0, ge=0)
    normalized: int = Field(default=0, ge=0)
    out_of_scope: int = Field(default=0, ge=0)
    valid_listings: int = Field(default=0, ge=0)
    rejected: int = Field(default=0, ge=0)
    duplicates: int = Field(default=0, ge=0)
    possible_duplicates: int = Field(default=0, ge=0)
    previously_seen: int = Field(default=0, ge=0)
    new_jobs: int = Field(default=0, ge=0)
    updated_jobs: int = Field(default=0, ge=0)
    persisted: int = Field(default=0, ge=0)
    selected: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
    error_type: str | None = None
    error: str | None = None

    @property
    def executed(self) -> bool:
        return self.outcome != SourceOutcome.SKIPPED

    @property
    def failed(self) -> bool:
        return self.outcome in _FAILED

    @property
    def retries(self) -> int:
        return max(0, self.attempts - 1)


class PipelineMetrics(BaseModel):
    """Counts for one manager run. Every stage adds to these; nothing is inferred."""

    model_config = ConfigDict(extra="forbid")

    sources_queried: int = Field(default=0, ge=0)
    sources_failed: int = Field(default=0, ge=0)
    sources_skipped: int = Field(default=0, ge=0)
    listings_discovered: int = Field(default=0, ge=0)
    normalized_listings: int = Field(default=0, ge=0)
    out_of_scope_listings: int = Field(
        default=0, ge=0, description="title matched none of the search keywords; not stored"
    )
    valid_listings: int = Field(default=0, ge=0)
    invalid_listings: int = Field(default=0, ge=0)
    duplicates_removed: int = Field(default=0, ge=0)
    possible_duplicates: int = Field(default=0, ge=0)
    previously_seen: int = Field(default=0, ge=0)
    new_jobs: int = Field(default=0, ge=0)
    updated_jobs: int = Field(default=0, ge=0)
    jobs_evaluated: int = Field(default=0, ge=0, description="canonical jobs seen this run")
    jobs_scored: int = Field(default=0, ge=0, description="scores computed this run")
    high_fit_jobs: int = Field(default=0, ge=0)
    blocked_jobs: int = Field(default=0, ge=0)
    selected: int = Field(default=0, ge=0)
    packages_generated: int = Field(default=0, ge=0)
    awaiting_review: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
    per_source: list[SourceRunMetrics] = Field(default_factory=list)

    @classmethod
    def from_sources(cls, per_source: list[SourceRunMetrics]) -> PipelineMetrics:
        """Aggregate the source-level counts; later stages fill in the rest."""
        executed = [s for s in per_source if s.executed]
        return cls(
            sources_queried=len(executed),
            sources_failed=sum(s.failed for s in per_source),
            sources_skipped=len(per_source) - len(executed),
            listings_discovered=sum(s.listings_discovered for s in executed),
            normalized_listings=sum(s.normalized for s in executed),
            out_of_scope_listings=sum(s.out_of_scope for s in executed),
            valid_listings=sum(s.valid_listings for s in executed),
            invalid_listings=sum(s.rejected for s in executed),
            duplicates_removed=sum(s.duplicates for s in executed),
            possible_duplicates=sum(s.possible_duplicates for s in executed),
            previously_seen=sum(s.previously_seen for s in executed),
            new_jobs=sum(s.new_jobs for s in executed),
            updated_jobs=sum(s.updated_jobs for s in executed),
            errors=sum(s.errors for s in per_source),
            per_source=per_source,
        )

    def consistency_issues(self) -> list[str]:
        """Arithmetic that must hold for a completed run. Returned, not raised, so a
        partial run can still be recorded and inspected."""
        issues: list[str] = []
        if self.normalized_listings > self.listings_discovered:
            issues.append("normalized exceeds discovered")
        if (
            self.valid_listings + self.invalid_listings + self.out_of_scope_listings
            > self.listings_discovered
        ):
            issues.append("valid + invalid + out of scope exceeds discovered")
        classified = self.duplicates_removed + self.previously_seen + self.new_jobs
        if classified > self.valid_listings:
            issues.append("duplicates + previously seen + new exceeds valid")
        if self.jobs_scored > self.jobs_evaluated:
            issues.append("scored exceeds evaluated")
        if self.high_fit_jobs > self.jobs_evaluated:
            issues.append("high-fit exceeds evaluated")
        if self.selected > self.jobs_evaluated:
            issues.append("selected exceeds evaluated")
        if self.awaiting_review > self.packages_generated:
            issues.append("awaiting review exceeds packages generated")
        if self.per_source:
            executed = [s for s in self.per_source if s.executed]
            if len(executed) != self.sources_queried:
                issues.append("per-source entries do not match sources queried")
            if sum(s.listings_discovered for s in executed) != self.listings_discovered:
                issues.append("per-source discovered does not sum to total")
            if sum(s.selected for s in self.per_source) != self.selected:
                issues.append("per-source selected does not sum to total")
        return issues
