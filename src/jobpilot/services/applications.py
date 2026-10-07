"""Application lifecycle service — the only code that changes ``Application.status``.

Every change is checked against ``APPLICATION_MACHINE`` (edge + actor), then against
business preconditions, then recorded in the append-only transition log. The ORM and the
database repeat the critical checks, so a bug here cannot silently approve or submit.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import Actor, ApplicationStatus, JobStatus
from jobpilot.domain.errors import NotFoundError, PreconditionFailed
from jobpilot.domain.state_machine import APPLICATION_MACHINE, EDITABLE_APPLICATION_STATES
from jobpilot.storage.models import Application, ApplicationMaterial, ApplicationTransition, Job

A = ApplicationStatus


class AnswerItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str = Field(min_length=1)
    answer: str
    fact_ids: tuple[str, ...] = ()


class MaterialsInput(BaseModel):
    """A reviewable application package (one revision)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    generator: str = Field(min_length=1, description="template | llm:<model> | user")
    resume_id: str | None = None
    resume_reason: str | None = None
    match_explanation: str | None = None
    concerns: tuple[str, ...] = ()
    cover_letter: str | None = None
    answers: tuple[AnswerItem, ...] = ()
    recruiter_message: str | None = None
    guard_findings: tuple[dict[str, Any], ...] = ()
    strategy: dict[str, Any] | None = None


class ApplicationService:
    def __init__(self, session: Session, clock: Clock) -> None:
        self._s = session
        self._clock = clock

    # ------------------------------------------------------------------ queries

    def get(self, application_id: str) -> Application:
        app = self._s.get(Application, application_id)
        if app is None:
            raise NotFoundError(f"application {application_id} not found")
        return app

    def latest_material(self, application_id: str) -> ApplicationMaterial | None:
        stmt = (
            select(ApplicationMaterial)
            .where(ApplicationMaterial.application_id == application_id)
            .order_by(ApplicationMaterial.revision.desc())
            .limit(1)
        )
        return self._s.scalars(stmt).first()

    # ------------------------------------------------------------------ commands

    def create_for_job(self, job_id: str) -> Application:
        """Open an application for a shortlisted, canonical job (SYSTEM action)."""
        job = self._s.get(Job, job_id)
        if job is None:
            raise NotFoundError(f"job {job_id} not found")
        if job.status != JobStatus.SHORTLISTED:
            raise PreconditionFailed(f"job {job_id} is {job.status}, not SHORTLISTED")
        if not job.is_canonical:
            raise PreconditionFailed(f"job {job_id} is a duplicate; apply via its canonical job")
        existing = self._s.scalars(
            select(Application.id).where(Application.job_id == job.id)
        ).first()
        if existing is not None:
            raise PreconditionFailed(f"job {job_id} already has an application ({existing})")
        if job.duplicate_group_id:
            clash = self._s.scalars(
                select(Application.id)
                .join(Job, Application.job_id == Job.id)
                .where(Job.duplicate_group_id == job.duplicate_group_id)
            ).first()
            if clash:
                raise PreconditionFailed(
                    f"duplicate group {job.duplicate_group_id} already has application {clash}"
                )
        APPLICATION_MACHINE.check(None, A.MATERIALS_PENDING, Actor.SYSTEM)
        now = self._clock.now()
        app = Application(
            job=job,
            status=A.MATERIALS_PENDING,
            company=job.company,
            role=job.title,
            source=job.source,
            application_url=job.application_url or job.job_url,
            created_at=now,
            updated_at=now,
        )
        self._s.add(app)
        self._s.flush()
        self._record(app, None, A.MATERIALS_PENDING, Actor.SYSTEM, "created for shortlisted job")
        return app

    def add_materials(
        self, application_id: str, materials: MaterialsInput, actor: Actor
    ) -> ApplicationMaterial:
        """Add a new material revision. Only allowed before approval (edit = new revision)."""
        app = self.get(application_id)
        if app.status not in EDITABLE_APPLICATION_STATES:
            raise PreconditionFailed(
                f"materials can only change in {sorted(EDITABLE_APPLICATION_STATES)}; "
                f"application is {app.status} (revoke approval first)"
            )
        current = self._s.scalar(
            select(func.max(ApplicationMaterial.revision)).where(
                ApplicationMaterial.application_id == application_id
            )
        )
        material = ApplicationMaterial(
            application_id=application_id,
            revision=(current or 0) + 1,
            created_by=actor,
            generator=materials.generator,
            resume_id=materials.resume_id,
            resume_reason=materials.resume_reason,
            match_explanation=materials.match_explanation,
            concerns=list(materials.concerns),
            cover_letter=materials.cover_letter,
            answers=[a.model_dump() for a in materials.answers],
            recruiter_message=materials.recruiter_message,
            guard_findings=list(materials.guard_findings),
            strategy=materials.strategy,
            created_at=self._clock.now(),
        )
        self._s.add(material)
        app.updated_at = self._clock.now()
        self._s.flush()
        return material

    def transition(
        self,
        application_id: str,
        target: ApplicationStatus,
        actor: Actor,
        reason: str | None = None,
    ) -> Application:
        app = self.get(application_id)
        source = app.status
        APPLICATION_MACHINE.check(source, target, actor)
        now = self._clock.now()
        material_id: str | None = None

        if target in {A.READY_FOR_REVIEW, A.APPROVED}:
            latest = self.latest_material(app.id)
            if latest is None:
                raise PreconditionFailed("no application materials exist yet")
            material_id = latest.id

        if target == A.APPROVED and source == A.READY_FOR_REVIEW:
            # Approval pins the exact revision the user reviewed.
            app.approved_material_id = material_id
            app.approved_at = now
        elif source == A.APPROVED and target == A.READY_FOR_REVIEW:
            app.approved_material_id = None
            app.approved_at = None
        if target == A.APPLICATION_OPENED and app.opened_at is None:
            app.opened_at = now
        if target == A.SUBMITTED:
            if app.approved_at is None:  # unreachable via the table; kept as a tripwire
                raise PreconditionFailed("cannot submit an application that was never approved")
            app.submitted_at = now
        if target in {A.USER_REJECTED, A.EMPLOYER_REJECTED}:
            app.rejection_reason = reason

        app.status = target  # ORM guard re-checks the edge
        app.updated_at = now
        self._s.flush()
        self._record(app, source, target, actor, reason, material_id)
        return app

    def approve(self, application_id: str, actor: Actor) -> Application:
        """Approve the latest material revision. The state machine only accepts USER."""
        return self.transition(application_id, A.APPROVED, actor)

    def set_follow_up(self, application_id: str, when: Any, note: str | None = None) -> None:
        app = self.get(application_id)
        app.follow_up_date = when
        if note:
            app.notes = note if not app.notes else f"{app.notes}\n{note}"
        app.updated_at = self._clock.now()
        self._s.flush()

    # ------------------------------------------------------------------ internals

    def _record(
        self,
        app: Application,
        source: ApplicationStatus | None,
        target: ApplicationStatus,
        actor: Actor,
        reason: str | None,
        material_id: str | None = None,
    ) -> None:
        self._s.add(
            ApplicationTransition(
                application_id=app.id,
                from_status=source,
                to_status=target,
                actor=actor,
                reason=reason,
                material_id=material_id,
                at=self._clock.now(),
            )
        )
        self._s.flush()
