from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import Actor, ApplicationStatus, JobStatus
from jobpilot.domain.errors import ActorNotPermitted, IllegalTransition, PreconditionFailed
from jobpilot.pipeline.dedupe import decide, fingerprint
from jobpilot.services.applications import AnswerItem, ApplicationService, MaterialsInput
from jobpilot.services.jobs import JobService
from jobpilot.storage.models import ApplicationTransition, Job
from tests.factories import make_draft

A = ApplicationStatus
USER, SYSTEM = Actor.USER, Actor.SYSTEM
MATERIALS = MaterialsInput(
    generator="template",
    match_explanation="Python and SQL match",
    concerns=("Asks for 1-2 years",),
    answers=(AnswerItem(question="Notice period?", answer="Immediate", fact_ids=("ans.np",)),),
)


def shortlisted_job(session: Session, clock: FixedClock, **draft: object) -> Job:
    jobs = JobService(session, clock)
    d = make_draft(**draft)
    fp = fingerprint(d)
    result = jobs.ingest(d, decide(fp, jobs.dedupe_candidates(fp)), run_id=None)
    jobs.transition(result.job.id, JobStatus.SCREENED, SYSTEM)
    jobs.transition(result.job.id, JobStatus.SHORTLISTED, SYSTEM)
    return result.job


@pytest.fixture
def svc(session: Session, clock: FixedClock) -> ApplicationService:
    return ApplicationService(session, clock)


@pytest.fixture
def ready_app(session: Session, clock: FixedClock, svc: ApplicationService) -> str:
    job = shortlisted_job(session, clock)
    app = svc.create_for_job(job.id)
    svc.add_materials(app.id, MATERIALS, SYSTEM)
    svc.transition(app.id, A.READY_FOR_REVIEW, SYSTEM)
    return app.id


def history(session: Session, app_id: str) -> list[tuple[str | None, str, str]]:
    rows = session.scalars(
        select(ApplicationTransition)
        .where(ApplicationTransition.application_id == app_id)
        .order_by(ApplicationTransition.at, ApplicationTransition.id)
    )
    return [(r.from_status and r.from_status.value, r.to_status.value, r.actor.value) for r in rows]


def test_happy_path_with_full_audit(
    session: Session, clock: FixedClock, svc: ApplicationService, ready_app: str
) -> None:
    clock.advance(timedelta(minutes=1))
    svc.approve(ready_app, USER)
    clock.advance(timedelta(minutes=1))
    svc.transition(ready_app, A.APPLICATION_OPENED, USER)
    clock.advance(timedelta(minutes=1))
    app = svc.transition(ready_app, A.SUBMITTED, USER)
    assert app.approved_at is not None and app.submitted_at is not None
    assert app.approved_at < app.submitted_at
    assert app.approved_material_id == svc.latest_material(ready_app).id  # type: ignore[union-attr]
    assert history(session, ready_app) == [
        (None, "MATERIALS_PENDING", "SYSTEM"),
        ("MATERIALS_PENDING", "READY_FOR_REVIEW", "SYSTEM"),
        ("READY_FOR_REVIEW", "APPROVED", "USER"),
        ("APPROVED", "APPLICATION_OPENED", "USER"),
        ("APPLICATION_OPENED", "SUBMITTED", "USER"),
    ]
    session.commit()  # DB constraints accept the final state


def test_system_cannot_approve(svc: ApplicationService, ready_app: str) -> None:
    with pytest.raises(ActorNotPermitted):
        svc.approve(ready_app, SYSTEM)
    assert svc.get(ready_app).status == A.READY_FOR_REVIEW


def test_cannot_skip_approval(svc: ApplicationService, ready_app: str) -> None:
    for target in (A.APPLICATION_OPENED, A.SUBMITTED):
        with pytest.raises(IllegalTransition):
            svc.transition(ready_app, target, USER)


def test_system_cannot_submit(svc: ApplicationService, ready_app: str) -> None:
    svc.approve(ready_app, USER)
    svc.transition(ready_app, A.APPLICATION_OPENED, USER)
    with pytest.raises(ActorNotPermitted):
        svc.transition(ready_app, A.SUBMITTED, SYSTEM)
    # the system may only report that a human is needed
    assert svc.transition(ready_app, A.BLOCKED_NEEDS_HUMAN, SYSTEM).status == A.BLOCKED_NEEDS_HUMAN
    assert svc.transition(ready_app, A.SUBMITTED, USER).status == A.SUBMITTED


def test_review_requires_materials(
    session: Session, clock: FixedClock, svc: ApplicationService
) -> None:
    app = svc.create_for_job(shortlisted_job(session, clock).id)
    with pytest.raises(PreconditionFailed, match="no application materials"):
        svc.transition(app.id, A.READY_FOR_REVIEW, SYSTEM)


def test_edit_creates_revision_and_approval_pins_it(
    svc: ApplicationService, ready_app: str
) -> None:
    edited = MATERIALS.model_copy(update={"generator": "user", "cover_letter": "My edit"})
    rev2 = svc.add_materials(ready_app, edited, USER)
    assert rev2.revision == 2
    app = svc.approve(ready_app, USER)
    assert app.approved_material_id == rev2.id


def test_materials_frozen_after_approval(svc: ApplicationService, ready_app: str) -> None:
    svc.approve(ready_app, USER)
    with pytest.raises(PreconditionFailed, match="revoke approval"):
        svc.add_materials(ready_app, MATERIALS, USER)
    app = svc.transition(ready_app, A.READY_FOR_REVIEW, USER)  # revoke
    assert app.approved_at is None and app.approved_material_id is None
    assert svc.add_materials(ready_app, MATERIALS, USER).revision == 2


@pytest.mark.parametrize("target", [A.USER_REJECTED, A.SAVED_FOR_LATER, A.SKIPPED])
def test_review_decisions(
    svc: ApplicationService, ready_app: str, target: ApplicationStatus
) -> None:
    app = svc.transition(ready_app, target, USER, reason="not now")
    assert app.status == target
    if target == A.USER_REJECTED:
        assert app.rejection_reason == "not now"
        with pytest.raises(IllegalTransition):
            svc.approve(ready_app, USER)
    else:
        assert svc.transition(ready_app, A.READY_FOR_REVIEW, USER).status == A.READY_FOR_REVIEW


def test_create_requires_shortlisted_canonical_job(
    session: Session, clock: FixedClock, svc: ApplicationService
) -> None:
    jobs = JobService(session, clock)
    d = make_draft()
    job = jobs.ingest(d, decide(fingerprint(d), []), None).job
    with pytest.raises(PreconditionFailed, match="not SHORTLISTED"):
        svc.create_for_job(job.id)

    shortlisted = shortlisted_job(
        session, clock, source_job_id="2", job_url="https://x.test/2", title="Data Engineer"
    )
    svc.create_for_job(shortlisted.id)
    with pytest.raises(PreconditionFailed, match="already has an application"):
        svc.create_for_job(shortlisted.id)


def test_duplicate_jobs_cannot_get_applications(
    session: Session, clock: FixedClock, svc: ApplicationService
) -> None:
    canonical = shortlisted_job(session, clock)
    jobs = JobService(session, clock)
    dup = make_draft(
        source="adzuna", source_job_id="az1", job_url="https://adzuna.test/1", location="Bangalore"
    )
    fp = fingerprint(dup)
    dup_job = jobs.ingest(dup, decide(fp, jobs.dedupe_candidates(fp)), None).job
    assert dup_job.is_canonical is False
    assert dup_job.duplicate_group_id == canonical.id == canonical.duplicate_group_id
    jobs.transition(dup_job.id, JobStatus.SCREENED, SYSTEM)
    jobs.transition(dup_job.id, JobStatus.SHORTLISTED, SYSTEM)
    with pytest.raises(PreconditionFailed, match="duplicate"):
        svc.create_for_job(dup_job.id)


def test_terminal_states_are_final(svc: ApplicationService, ready_app: str) -> None:
    svc.approve(ready_app, USER)
    svc.transition(ready_app, A.WITHDRAWN, USER)
    for target in A:
        if target != A.WITHDRAWN:
            with pytest.raises(IllegalTransition):
                svc.transition(ready_app, target, USER)
