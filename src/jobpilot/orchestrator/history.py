"""Read past runs back from the database (for `jobpilot runs`)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from jobpilot.domain.enums import EventLevel
from jobpilot.domain.errors import NotFoundError
from jobpilot.observability.metrics import PipelineMetrics
from jobpilot.orchestrator.manager import RunResult, SelectedJob
from jobpilot.storage.models import AgentEvent, AgentRun, Job, JobSelection, SearchProfile


@dataclass(frozen=True, slots=True)
class RunRow:
    run: AgentRun
    search_profile: str | None

    @property
    def duration_seconds(self) -> float | None:
        if self.run.finished_at is None:
            return None
        return (self.run.finished_at - self.run.started_at).total_seconds()


def list_runs(session: Session, limit: int = 20) -> list[RunRow]:
    """Most recent top-level (manager) runs first."""
    stmt = (
        select(AgentRun, SearchProfile.name)
        .outerjoin(SearchProfile, AgentRun.search_profile_id == SearchProfile.id)
        .where(AgentRun.parent_run_id.is_(None))
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
        .limit(limit)
    )
    return [RunRow(run, name) for run, name in session.execute(stmt).all()]


def resolve_run_id(session: Session, ref: str) -> str:
    """Accept a full run id or a unique prefix (at least 6 characters)."""
    ref = ref.strip().upper()
    if len(ref) < 6:
        raise NotFoundError("give at least 6 characters of the run id")
    matches = session.scalars(
        select(AgentRun.id).where(AgentRun.parent_run_id.is_(None), AgentRun.id.startswith(ref))
    ).all()
    if not matches:
        raise NotFoundError(f"no run matches {ref!r}")
    if len(matches) > 1:
        raise NotFoundError(f"{ref!r} is ambiguous ({len(matches)} runs); give more characters")
    return matches[0]


def load_run(session: Session, run_id: str) -> tuple[RunResult, list[AgentEvent]]:
    """The stored run as a RunResult, plus its warning/error events (incl. sources)."""
    row = session.execute(
        select(AgentRun, SearchProfile.name)
        .outerjoin(SearchProfile, AgentRun.search_profile_id == SearchProfile.id)
        .where(AgentRun.id == run_id)
    ).first()
    if row is None:
        raise NotFoundError(f"run {run_id} not found")
    run, profile_name = row
    selections = session.execute(
        select(JobSelection, Job)
        .join(Job, JobSelection.job_id == Job.id)
        .where(JobSelection.run_id == run_id)
        .order_by(JobSelection.rank)
    ).all()
    selected = [
        SelectedJob(
            job_id=job.id,
            rank=sel.rank,
            score=sel.score,
            title=job.title,
            company=job.company,
            source=job.source,
            url=job.application_url or job.job_url,
        )
        for sel, job in selections
    ]
    child_ids = select(AgentRun.id).where(AgentRun.parent_run_id == run_id)
    problems = session.scalars(
        select(AgentEvent)
        .where(
            or_(AgentEvent.run_id == run_id, AgentEvent.run_id.in_(child_ids)),
            AgentEvent.level.in_([EventLevel.WARNING, EventLevel.ERROR]),
        )
        .order_by(AgentEvent.at, AgentEvent.seq)
    ).all()
    finished = run.finished_at or run.started_at
    result = RunResult(
        run_id=run.id,
        search_profile=profile_name or "?",
        status=run.status,
        dry_run=False,
        started_at=run.started_at,
        finished_at=finished,
        duration_seconds=(finished - run.started_at).total_seconds(),
        metrics=PipelineMetrics.model_validate(run.metrics or {}),
        selected=selected,
    )
    return result, list(problems)
