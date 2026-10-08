"""Engine A preparation: shortlisted job -> strategy -> grounded package -> your review queue.

Nothing here approves or submits. A package with guard findings (an unverified fact, an
invented number) stays in MATERIALS_PENDING with the findings attached, so it never
reaches review looking finished.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import Actor, ApplicationStatus, JobStatus
from jobpilot.prep.package import JobContext, build_package, choose_resume
from jobpilot.prep.strategy import ApplicationStrategy, StrategyDecision, decide
from jobpilot.profile.models import CandidateProfile, ResumeVariant
from jobpilot.scoring.models import ScoreResult
from jobpilot.services.applications import ApplicationService
from jobpilot.sources.base import AutomationLevel
from jobpilot.storage.models import Application, Job, JobScore, JobSelection

A = ApplicationStatus


@dataclass(frozen=True, slots=True)
class PrepOutcome:
    job_id: str
    company: str
    title: str
    decision: StrategyDecision
    application_id: str | None
    findings: int


def latest_score(session: Session, job_id: str) -> ScoreResult | None:
    row = session.scalars(
        select(JobScore).where(JobScore.job_id == job_id).order_by(JobScore.scored_at.desc())
    ).first()
    if row is None:
        return None
    return ScoreResult.model_validate(
        {
            "score": round(row.score),
            "blocked": row.blocked,
            "blockers": row.blockers or [],
            "reasons": row.reasons or [],
            "config_hash": row.scoring_config_hash,
        }
    )


class PreparationService:
    def __init__(
        self,
        session: Session,
        clock: Clock,
        *,
        channel_for: Callable[[str], AutomationLevel],
        min_score: float,
        high_fit: float,
    ) -> None:
        self._s = session
        self._apps = ApplicationService(session, clock)
        self._channel_for = channel_for
        self._min_score = min_score
        self._high_fit = high_fit

    def pending_jobs(self, limit: int) -> list[Job]:
        """Shortlisted canonical jobs with no application yet, best selection first."""
        best = (
            select(JobSelection.job_id, func.max(JobSelection.score).label("score"))
            .group_by(JobSelection.job_id)
            .subquery()
        )
        stmt = (
            select(Job)
            .join(best, best.c.job_id == Job.id)
            .outerjoin(Application, Application.job_id == Job.id)
            .where(
                Job.status == JobStatus.SHORTLISTED,
                Job.is_canonical.is_(True),
                Application.id.is_(None),
            )
            .order_by(best.c.score.desc(), Job.discovered_at)
            .limit(limit)
        )
        return list(self._s.scalars(stmt))

    def strategy_for(
        self,
        profile: CandidateProfile,
        job: Job,
        resumes: Sequence[ResumeVariant],
        files_present: set[str],
        outreach_contact: str | None = None,
    ) -> ApplicationStrategy:
        score = latest_score(self._s, job.id)
        if score is None:
            raise ValueError(f"job {job.id} has not been scored")
        context = JobContext(job.title, job.company, job.description, tuple(job.skills or []))
        return decide(
            score,
            self._channel_for(job.source),
            min_score=self._min_score,
            high_fit=self._high_fit,
            resume=choose_resume(resumes, context, files_present),
            outreach_contact=outreach_contact,
            company=job.company,
        )

    def prepare(
        self,
        profile: CandidateProfile,
        job: Job,
        resumes: Sequence[ResumeVariant],
        files_present: set[str],
        outreach_contact: str | None = None,
    ) -> PrepOutcome:
        strategy = self.strategy_for(profile, job, resumes, files_present, outreach_contact)
        if strategy.decision == StrategyDecision.DO_NOT_APPLY:
            return PrepOutcome(job.id, job.company, job.title, strategy.decision, None, 0)
        context = JobContext(job.title, job.company, job.description, tuple(job.skills or []))
        materials, findings = build_package(profile, context, strategy)
        # The chosen resume variant travels in the strategy (resume_id references stored
        # resume rows, which V0 does not create).
        materials = materials.model_copy(update={"strategy": strategy.model_dump(mode="json")})
        app = self._apps.create_for_job(job.id)
        self._apps.add_materials(app.id, materials, Actor.SYSTEM)
        if not findings:
            self._apps.transition(app.id, A.READY_FOR_REVIEW, Actor.SYSTEM, "package passed guard")
        return PrepOutcome(job.id, job.company, job.title, strategy.decision, app.id, len(findings))

    def prepare_pending(
        self,
        profile: CandidateProfile,
        resumes: Sequence[ResumeVariant],
        files_present: set[str],
        *,
        limit: int,
        contacts: Callable[[str], str | None] = lambda _company: None,
    ) -> list[PrepOutcome]:
        return [
            self.prepare(profile, job, resumes, files_present, contacts(job.company))
            for job in self.pending_jobs(limit)
        ]
