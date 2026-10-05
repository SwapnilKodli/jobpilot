from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from jobpilot.domain.enums import (
    Actor,
    ApplicationStatus,
    EventLevel,
    JobStatus,
    RunStatus,
    RunTrigger,
)
from jobpilot.domain.errors import IllegalTransition
from jobpilot.storage.models import (
    AgentEvent,
    AgentRun,
    Application,
    ApplicationMaterial,
    ApplicationTransition,
    CandidateProfileSnapshot,
    Company,
    Job,
    JobScore,
    Resume,
    SearchProfile,
)

T = datetime(2026, 10, 5, 12, tzinfo=UTC)


def make_job(**kw: object) -> Job:
    data: dict[str, object] = {
        "source": "greenhouse",
        "source_job_id": "1",
        "company": "Acme",
        "title": "Software Engineer",
        "job_url": "https://x.test/1",
        "discovered_at": T,
        "last_seen_at": T,
        "content_hash": "h",
        "company_key": "acme",
        "title_key": "software engineer",
        "status": JobStatus.DISCOVERED,
    }
    data.update(kw)
    return Job(**data)


def make_app(job: Job, **kw: object) -> Application:
    data: dict[str, object] = {
        "job_id": job.id,
        "status": ApplicationStatus.MATERIALS_PENDING,
        "company": job.company,
        "role": job.title,
        "source": job.source,
        "created_at": T,
        "updated_at": T,
    }
    data.update(kw)
    return Application(**data)


def test_all_entities_roundtrip(session: Session) -> None:
    company = Company(
        name="Acme", normalized_name="acme", created_at=T, updated_at=T, tags=["startup"]
    )
    session.add(company)
    session.flush()
    job = make_job(company_id=company.id, skills=["python"])
    session.add(job)
    snapshot = CandidateProfileSnapshot(
        content_hash="c" * 64, content={"a": 1}, source_path="p", created_at=T
    )
    sp = SearchProfile(name="swe", config={"x": 1}, config_hash="h", updated_at=T)
    session.add_all([snapshot, sp])
    session.flush()
    resume = Resume(
        variant_key="swe", label="SWE", file_path="swe.pdf", file_sha256="s" * 64, created_at=T
    )
    score = JobScore(
        job_id=job.id, search_profile_id=sp.id, profile_version_id=snapshot.id,
        scoring_config_hash="h", score=80, blocked=False, reasons=[{"factor": "x"}], scored_at=T,
    )  # fmt: skip
    session.add_all([resume, score])
    session.flush()
    app = make_app(job)
    session.add(app)
    session.flush()
    material = ApplicationMaterial(
        application_id=app.id,
        revision=1,
        created_by=Actor.SYSTEM,
        generator="template",
        created_at=T,
    )
    run = AgentRun(
        component="manager", trigger=RunTrigger.MANUAL, status=RunStatus.RUNNING, started_at=T
    )
    session.add_all([material, run])
    session.flush()
    session.add(
        AgentEvent(
            run_id=run.id, seq=1, at=T, level=EventLevel.INFO, component="m", event="run.started"
        )
    )
    session.commit()
    session.expire_all()

    loaded = session.scalars(select(Job)).one()
    assert loaded.posted_at is None
    assert loaded.discovered_at == T and loaded.discovered_at.tzinfo is not None
    assert loaded.company_ref is not None and loaded.company_ref.tags == ["startup"]
    assert loaded.application is not None
    assert loaded.application.approval_status.value == "PENDING"
    assert loaded.scores[0].score == 80
    assert len(loaded.application.materials) == 1


def test_naive_datetimes_rejected(session: Session) -> None:
    session.add(make_job(discovered_at=datetime(2026, 1, 1)))
    with pytest.raises(StatementError, match="naive"):
        session.flush()


def test_unique_source_job_id(session: Session) -> None:
    session.add_all([make_job(), make_job()])
    with pytest.raises(IntegrityError):
        session.flush()


def test_one_application_per_job(session: Session) -> None:
    job = make_job()
    session.add(job)
    session.flush()
    session.add_all([make_app(job), make_app(job)])
    with pytest.raises(IntegrityError):
        session.flush()


def test_foreign_keys_enforced(session: Session) -> None:
    session.add(make_job(company_id="does-not-exist"))
    with pytest.raises(IntegrityError):
        session.flush()


def test_enum_values_checked_in_db(session: Session) -> None:
    job = make_job()
    session.add(job)
    session.flush()
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE jobs SET status = 'HACKED'"))


def test_orm_guard_blocks_illegal_status_assignment(session: Session) -> None:
    job = make_job()
    session.add(job)
    session.flush()
    app = make_app(job)
    with pytest.raises(IllegalTransition):
        app.status = ApplicationStatus.SUBMITTED
    with pytest.raises(IllegalTransition):
        make_app(job, status=ApplicationStatus.APPROVED)
    with pytest.raises(IllegalTransition):
        job.status = JobStatus.SHORTLISTED  # must be SCREENED first


def test_db_refuses_submission_without_approval(session: Session) -> None:
    """Even raw SQL that bypasses the ORM cannot record a submission without approval."""
    job = make_job()
    session.add(job)
    session.flush()
    app = make_app(job)
    session.add(app)
    session.flush()
    with pytest.raises(IntegrityError, match=r"submitted_requires_approval|approved_states"):
        session.execute(
            text("UPDATE applications SET status='SUBMITTED', submitted_at=:t WHERE id=:id"),
            {"t": T.isoformat(), "id": app.id},
        )


def test_db_refuses_approved_status_without_approval_record(session: Session) -> None:
    job = make_job()
    session.add(job)
    session.flush()
    app = make_app(job)
    session.add(app)
    session.flush()
    with pytest.raises(IntegrityError, match="approved_states_have_approval"):
        session.execute(
            text("UPDATE applications SET status='APPROVED' WHERE id=:id"), {"id": app.id}
        )


def test_transitions_are_append_only(session: Session) -> None:
    job = make_job()
    session.add(job)
    session.flush()
    app = make_app(job)
    session.add(app)
    session.flush()
    session.add(
        ApplicationTransition(
            application_id=app.id,
            to_status=ApplicationStatus.MATERIALS_PENDING,
            actor=Actor.SYSTEM,
            at=T,
        )
    )
    session.flush()
    with pytest.raises(IntegrityError, match="append-only"):
        session.execute(text("UPDATE application_transitions SET actor='USER'"))
    with pytest.raises(IntegrityError, match="append-only"):
        session.execute(text("DELETE FROM application_transitions"))


def test_run_finished_iff_not_running(session: Session) -> None:
    session.add(
        AgentRun(component="m", trigger=RunTrigger.MANUAL, status=RunStatus.SUCCEEDED, started_at=T)
    )
    with pytest.raises(IntegrityError):
        session.flush()


def test_score_range_checked(session: Session) -> None:
    job = make_job()
    session.add(job)
    session.flush()
    session.add(
        JobScore(
            job_id=job.id,
            scoring_config_hash="h",
            score=101,
            blocked=False,
            reasons=[],
            scored_at=T,
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()
