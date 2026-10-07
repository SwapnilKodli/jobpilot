from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import Actor, ApplicationStatus, JobStatus
from jobpilot.domain.errors import PreconditionFailed
from jobpilot.execution.executors import (
    APIExecutor,
    ExecutionBlocked,
    ExecutionRequest,
    ExecutionStatus,
    ExecutorRouter,
)
from jobpilot.pipeline.dedupe import decide, fingerprint
from jobpilot.services.applications import AnswerItem, ApplicationService, MaterialsInput
from jobpilot.services.execution import ApplicationExecutionService
from jobpilot.services.jobs import JobService
from jobpilot.sources.base import AutomationLevel
from jobpilot.storage.models import ApplicationAction
from tests.factories import make_draft

A = ApplicationStatus
CANDIDATE = {"name": "Asha Rao", "email": "asha@example.com"}


class FakeApi(APIExecutor):
    name = "fakeboard_api"

    def __init__(self, block: str | None = None) -> None:
        self.block = block
        self.requests: list[ExecutionRequest] = []

    def submit(self, request: ExecutionRequest) -> list[str]:
        self.requests.append(request)
        if self.block:
            raise ExecutionBlocked(self.block)
        return ["name", "email", "resume", "answers"]


def approved_app(
    session: Session, clock: FixedClock, url: str | None = "https://x.test/apply"
) -> str:
    jobs = JobService(session, clock)
    d = make_draft(application_url=url, job_url="https://x.test/job")
    job = jobs.ingest(d, decide(fingerprint(d), []), None).job
    jobs.transition(job.id, JobStatus.SCREENED, Actor.SYSTEM)
    jobs.transition(job.id, JobStatus.SHORTLISTED, Actor.SYSTEM)
    apps = ApplicationService(session, clock)
    app = apps.create_for_job(job.id)
    if url is None:
        app.application_url = None
    apps.add_materials(
        app.id,
        MaterialsInput(
            generator="template:v0",
            answers=(AnswerItem(question="Why us?", answer="Because.", fact_ids=("exp",)),),
            recruiter_message="Hi!",
            strategy={"decision": "HUMAN_ASSISTED", "resume": {"file": "ai.pdf"}},
        ),
        Actor.SYSTEM,
    )
    apps.transition(app.id, A.READY_FOR_REVIEW, Actor.SYSTEM)
    apps.approve(app.id, Actor.USER)
    return app.id


def service(
    session: Session, clock: FixedClock, tmp_path: Path, **kw: Any
) -> tuple[ApplicationExecutionService, list[str]]:
    opened: list[str] = []
    router = ExecutorRouter(tmp_path / "handoff", opener=lambda u: opened.append(u) or True, **kw)
    return ApplicationExecutionService(session, clock, router), opened


def test_human_assisted_opens_page_and_writes_handoff(
    session: Session, clock: FixedClock, tmp_path: Path
) -> None:
    app_id = approved_app(session, clock)
    svc, opened = service(session, clock, tmp_path)
    result = svc.execute(
        app_id, Actor.USER, channel=AutomationLevel.HUMAN_ASSISTED, candidate=CANDIDATE
    )
    assert result.status == ExecutionStatus.NEEDS_USER
    assert opened == ["https://x.test/apply"]
    handoff = Path(result.handoff_path or "").read_text(encoding="utf-8")
    assert "Why us?" in handoff and "Because." in handoff and "ai.pdf" in handoff
    assert "CAPTCHA" in handoff  # the rules say you handle verification yourself
    assert ApplicationService(session, clock).get(app_id).status == A.APPLICATION_OPENED
    action = session.scalars(select(ApplicationAction)).one()
    assert (action.executor, action.status) == ("human_assisted", "NEEDS_USER")
    svc.mark_submitted(app_id, Actor.USER)
    assert ApplicationService(session, clock).get(app_id).status == A.SUBMITTED


def test_manual_when_no_url(session: Session, clock: FixedClock, tmp_path: Path) -> None:
    app_id = approved_app(session, clock, url=None)
    ApplicationService(session, clock).get(app_id).application_url = None
    svc, opened = service(session, clock, tmp_path)
    result = svc.execute(
        app_id, Actor.USER, channel=AutomationLevel.HUMAN_ASSISTED, candidate=CANDIDATE
    )
    assert result.executor == "manual" and opened == []


def test_api_executor_submits_only_when_registered(
    session: Session, clock: FixedClock, tmp_path: Path
) -> None:
    app_id = approved_app(session, clock)
    api = FakeApi()
    svc, _ = service(session, clock, tmp_path, api_executors={"greenhouse": api})
    result = svc.execute(app_id, Actor.USER, channel=AutomationLevel.AUTOMATED, candidate=CANDIDATE)
    assert result.status == ExecutionStatus.COMPLETED
    assert api.requests[0].answers[0]["answer"] == "Because."
    assert ApplicationService(session, clock).get(app_id).status == A.SUBMITTED


def test_api_executor_stops_at_verification(
    session: Session, clock: FixedClock, tmp_path: Path
) -> None:
    app_id = approved_app(session, clock)
    svc, _ = service(
        session, clock, tmp_path, api_executors={"greenhouse": FakeApi(block="CAPTCHA required")}
    )
    result = svc.execute(app_id, Actor.USER, channel=AutomationLevel.AUTOMATED, candidate=CANDIDATE)
    assert result.status == ExecutionStatus.BLOCKED
    assert result.blockers == ["CAPTCHA required"]
    assert ApplicationService(session, clock).get(app_id).status == A.BLOCKED_NEEDS_HUMAN


def test_automated_without_api_falls_back_to_assisting(
    session: Session, clock: FixedClock, tmp_path: Path
) -> None:
    app_id = approved_app(session, clock)
    svc, opened = service(session, clock, tmp_path)
    result = svc.execute(app_id, Actor.USER, channel=AutomationLevel.AUTOMATED, candidate=CANDIDATE)
    assert result.executor == "human_assisted" and opened


def test_cannot_execute_unapproved(session: Session, clock: FixedClock, tmp_path: Path) -> None:
    app_id = approved_app(session, clock)
    ApplicationService(session, clock).transition(app_id, A.READY_FOR_REVIEW, Actor.USER)  # revoke
    svc, _ = service(session, clock, tmp_path)
    with pytest.raises(PreconditionFailed, match="not APPROVED"):
        svc.execute(app_id, Actor.USER, channel=AutomationLevel.HUMAN_ASSISTED, candidate=CANDIDATE)
