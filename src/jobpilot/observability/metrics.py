"""Pipeline funnel metrics stored on each run and rendered as a summary."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from jobpilot.domain.enums import RunStatus


class SourceRunMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    status: RunStatus = RunStatus.SUCCEEDED
    listings_discovered: int = Field(default=0, ge=0)
    valid_listings: int = Field(default=0, ge=0)
    invalid_listings: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)


class PipelineMetrics(BaseModel):
    """Counts for one manager run. Every stage adds to these; nothing is inferred."""

    model_config = ConfigDict(extra="forbid")

    sources_queried: int = Field(default=0, ge=0)
    listings_discovered: int = Field(default=0, ge=0)
    valid_listings: int = Field(default=0, ge=0)
    invalid_listings: int = Field(default=0, ge=0)
    duplicates_removed: int = Field(default=0, ge=0)
    possible_duplicates: int = Field(default=0, ge=0)
    previously_seen: int = Field(default=0, ge=0)
    new_jobs: int = Field(default=0, ge=0)
    jobs_scored: int = Field(default=0, ge=0)
    high_fit_jobs: int = Field(default=0, ge=0)
    blocked_jobs: int = Field(default=0, ge=0)
    packages_generated: int = Field(default=0, ge=0)
    awaiting_review: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
    per_source: list[SourceRunMetrics] = Field(default_factory=list)

    def consistency_issues(self) -> list[str]:
        """Arithmetic that must hold for a completed run. Returned, not raised, so a
        partial run can still be recorded and inspected."""
        issues: list[str] = []
        if self.valid_listings + self.invalid_listings > self.listings_discovered:
            issues.append("valid + invalid exceeds discovered")
        classified = self.duplicates_removed + self.previously_seen + self.new_jobs
        if classified > self.valid_listings:
            issues.append("duplicates + previously seen + new exceeds valid")
        if self.high_fit_jobs > self.jobs_scored:
            issues.append("high-fit exceeds scored")
        if self.awaiting_review > self.packages_generated:
            issues.append("awaiting review exceeds packages generated")
        if self.per_source:
            if len(self.per_source) != self.sources_queried:
                issues.append("per-source entries do not match sources queried")
            if sum(s.listings_discovered for s in self.per_source) != self.listings_discovered:
                issues.append("per-source discovered does not sum to total")
        return issues

    def render(self) -> str:
        rows = [
            ("Sources queried", self.sources_queried),
            ("Listings discovered", self.listings_discovered),
            ("Valid listings", self.valid_listings),
            ("Duplicates removed", self.duplicates_removed),
            ("Previously seen", self.previously_seen),
            ("New jobs", self.new_jobs),
            ("High-fit jobs", self.high_fit_jobs),
            ("Application packages generated", self.packages_generated),
            ("Awaiting review", self.awaiting_review),
        ]
        if self.possible_duplicates:
            rows.insert(4, ("Possible duplicates (kept)", self.possible_duplicates))
        if self.errors:
            rows.append(("Errors", self.errors))
        width = max(len(label) for label, _ in rows)
        lines = [f"{label + ':':<{width + 1}} {value}" for label, value in rows]
        for src in self.per_source:
            lines.append(
                f"  - {src.source}: {src.listings_discovered} found, {src.valid_listings} valid"
                + (f", {src.errors} errors" if src.errors else "")
                + (f" [{src.status.value}]" if src.status != RunStatus.SUCCEEDED else "")
            )
        return "\n".join(lines)
