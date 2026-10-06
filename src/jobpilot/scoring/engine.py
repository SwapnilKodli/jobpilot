"""Deterministic, explainable job scoring.

    score = round(100 * sum(points) / sum(weights))

Each configured factor contributes a `Reason` with points, max points, a tag and a
human-readable explanation. Blockers are separate: they never change the number, they
mark the job `blocked` so selection skips it while you can still see it.

No LLM is involved. A future, optional LLM note will be stored alongside — never inside —
this result.
"""

from __future__ import annotations

from datetime import datetime

from jobpilot.domain.clock import ensure_utc
from jobpilot.domain.enums import EmploymentType
from jobpilot.pipeline.normalize import extract_levels, normalize_title
from jobpilot.scoring.config import ScoringConfig
from jobpilot.scoring.factors import FACTORS, Context
from jobpilot.scoring.models import (
    Blocker,
    CandidateFacts,
    Reason,
    ScoreResult,
    ScoringJob,
    SearchCriteria,
)


class ScoringEngine:
    def __init__(self, config: ScoringConfig) -> None:
        self.config = config
        self._weights = {
            name: weight for name, weight in config.weights.model_dump().items() if weight > 0
        }
        unknown = set(self._weights) - set(FACTORS)
        if unknown:  # pragma: no cover - FactorWeights and FACTORS are kept in sync by tests
            raise ValueError(f"no implementation for factors {sorted(unknown)}")

    def score(
        self,
        job: ScoringJob,
        candidate: CandidateFacts,
        criteria: SearchCriteria,
        now: datetime,
    ) -> ScoreResult:
        ctx = Context(job, candidate, criteria, self.config, ensure_utc(now))
        reasons = [FACTORS[name](ctx, weight) for name, weight in self._weights.items()]
        total = sum(r.points for r in reasons)
        possible = sum(r.max_points for r in reasons)
        score = round(100 * total / possible) if possible else 0
        blockers = self._blockers(ctx, reasons)
        return ScoreResult(
            score=max(0, min(100, score)),
            blocked=bool(blockers),
            blockers=tuple(blockers),
            reasons=tuple(reasons),
            config_hash=self.config.config_hash,
        )

    def _blockers(self, ctx: Context, reasons: list[Reason]) -> list[Blocker]:
        rules = self.config.blockers
        out: list[Blocker] = []
        required = ctx.job.experience_min_years
        if required is not None:
            over = required - ctx.candidate.experience_years
            if rules.max_years_over_candidate is not None and over > rules.max_years_over_candidate:
                out.append(
                    Blocker(
                        rule="experience_gap",
                        explanation=(
                            f"Requires {required:g}+ years; that is {over:g} more than you have "
                            f"(limit {rules.max_years_over_candidate:g})"
                        ),
                        data={"required_years": required, "gap_years": over},
                    )
                )
            limit = ctx.criteria.max_experience_years
            if limit is not None and required > limit:
                out.append(
                    Blocker(
                        rule="search_max_experience",
                        explanation=f"Requires {required:g}+ years; this search allows {limit:g}",
                        data={"required_years": required, "limit": limit},
                    )
                )
        if rules.employment_type_mismatch:
            wanted = ctx.criteria.employment_types
            jt = ctx.job.employment_type
            compatible = jt == EmploymentType.FULL_TIME and EmploymentType.NEW_GRAD in wanted
            if wanted and jt != EmploymentType.UNKNOWN and jt not in wanted and not compatible:
                out.append(
                    Blocker(
                        rule="employment_type",
                        explanation=f"{jt.value} is not a target employment type",
                        data={"job": jt.value},
                    )
                )
        if rules.excluded_title_keywords and ctx.criteria.exclude_keywords:
            title = f" {normalize_title(ctx.job.title)} "
            hits = [
                kw for kw in ctx.criteria.exclude_keywords if f" {normalize_title(kw)} " in title
            ]
            if hits:
                out.append(
                    Blocker(
                        rule="excluded_keyword",
                        explanation=f"Title contains excluded keyword(s): {', '.join(hits)}",
                        data={"keywords": hits},
                    )
                )
        if rules.disallowed_title_levels:
            levels = extract_levels(normalize_title(ctx.job.title))
            hits = sorted(levels & set(rules.disallowed_title_levels))
            if hits:
                out.append(
                    Blocker(
                        rule="seniority",
                        explanation=f"Title is {', '.join(hits)}-level, above your current level",
                        data={"levels": hits},
                    )
                )
        if rules.location_mismatch:
            loc = next((r for r in reasons if r.factor == "location"), None)
            if loc is not None and loc.tag == "MISMATCH":
                out.append(
                    Blocker(rule="location", explanation=loc.explanation, data=dict(loc.data))
                )
        if rules.graduation_year_mismatch:
            edu = next((r for r in reasons if r.factor == "education"), None)
            if edu is not None and edu.tag == "MISMATCH":
                out.append(Blocker(rule="graduation_year", explanation=edu.explanation))
        return out
