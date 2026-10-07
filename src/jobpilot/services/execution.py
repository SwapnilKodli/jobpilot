"""Run an approved application through its executor and record what happened."""

from __future__ import annotations

from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import Actor, ApplicationStatus
from jobpilot.domain.errors import PreconditionFailed
from jobpilot.execution.executors import (
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    ExecutorRouter,
)
from jobpilot.services.applications import ApplicationService
from jobpilot.sources.base import AutomationLevel
from jobpilot.storage.models import ApplicationAction, ApplicationMaterial

A = ApplicationStatus


class ApplicationExecutionService:
    def __init__(self, session: Session, clock: Clock, router: ExecutorRouter) -> None:
        self._s = session
        self._clock = clock
        self._router = router
        self._apps = ApplicationService(session, clock)

    def execute(
        self,
        application_id: str,
        actor: Actor,
        *,
        channel: AutomationLevel,
        candidate: dict[str, str],
    ) -> ExecutionResult:
        """Only an APPROVED application can be executed, and only on your behalf
        (``actor`` is supplied by the user-facing entry point)."""
        app = self._apps.get(application_id)
        if app.status != A.APPROVED or app.approved_material_id is None:
            raise PreconditionFailed(f"application {application_id} is {app.status}, not APPROVED")
        material = self._s.get(ApplicationMaterial, app.approved_material_id)
        assert material is not None
        strategy = material.strategy or {}
        resume = (strategy.get("resume") or {}).get("file")
        request = ExecutionRequest(
            application_id=app.id,
            job_title=app.role,
            company=app.company,
            source=app.source,
            application_url=app.application_url,
            channel=channel,
            resume_file=resume,
            answers=list(material.answers or []),
            cover_letter=material.cover_letter,
            recruiter_message=material.recruiter_message,
            candidate=candidate,
        )
        executor = self._router.select(channel, app.source, bool(app.application_url))
        result = executor.execute(request, self._clock.now())
        self._s.add(
            ApplicationAction(
                application_id=app.id,
                executor=result.executor,
                channel=channel.value,
                status=result.status.value,
                action_taken=result.action_taken,
                fields_completed=result.fields_completed,
                fields_requiring_input=result.fields_requiring_input,
                blockers=result.blockers,
                next_action=result.next_action,
                handoff_path=result.handoff_path,
                at=result.at,
            )
        )
        if result.status in (
            ExecutionStatus.NEEDS_USER,
            ExecutionStatus.COMPLETED,
            ExecutionStatus.BLOCKED,
        ):
            self._apps.transition(app.id, A.APPLICATION_OPENED, actor, reason=result.action_taken)
        if result.status == ExecutionStatus.COMPLETED:
            self._apps.transition(app.id, A.SUBMITTED, actor, reason="submitted via platform API")
        elif result.status == ExecutionStatus.BLOCKED:
            self._apps.transition(
                app.id, A.BLOCKED_NEEDS_HUMAN, Actor.SYSTEM, reason="; ".join(result.blockers)
            )
        self._s.flush()
        return result

    def mark_submitted(self, application_id: str, actor: Actor) -> None:
        """You confirm you submitted it (after a human-assisted or manual handoff)."""
        self._apps.transition(application_id, A.SUBMITTED, actor, reason="confirmed by you")
