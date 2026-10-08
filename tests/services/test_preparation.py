from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.orm import Session

from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import ApplicationStatus
from jobpilot.prep.strategy import StrategyDecision
from jobpilot.profile.models import CandidateProfile
from jobpilot.services import preparation
from jobpilot.services.applications import ApplicationService
from jobpilot.services.preparation import PreparationService
from jobpilot.sources.base import AutomationLevel
from jobpilot.storage.models import Job, JobScore
from tests.prep.conftest import PROFILE
from tests.services.test_applications import shortlisted_job

REASON = {
    "factor": "role",
    "points": 30,
    "max_points": 30,
    "tag": "MATCH",
    "explanation": "Title matches",
}


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile.model_validate(PROFILE)


def scored_job(session: Session, clock: FixedClock, score: float, *, blocked: bool) -> Job:
    job = shortlisted_job(session, clock)
    session.add(
        JobScore(
            job_id=job.id, scoring_config_hash="h", score=score, blocked=blocked,
            reasons=[REASON], blockers=[], scored_at=clock.now(),
        )
    )  # fmt: skip
    session.flush()
    return job


def service(session: Session, clock: FixedClock) -> PreparationService:
    return PreparationService(
        session,
        clock,
        channel_for=lambda _source: AutomationLevel.HUMAN_ASSISTED,
        min_score=60,
        high_fit=80,
    )


def test_package_lands_in_review_with_its_strategy(
    session: Session, clock: FixedClock, profile: CandidateProfile
) -> None:
    job = scored_job(session, clock, 72, blocked=False)
    outcome = service(session, clock).prepare(profile, job, [], set(), "Ravi Menon (CEO)")
    assert outcome.decision == StrategyDecision.HUMAN_ASSISTED
    assert outcome.application_id is not None
    apps = ApplicationService(session, clock)
    assert apps.get(outcome.application_id).status == ApplicationStatus.READY_FOR_REVIEW
    material = apps.latest_material(outcome.application_id)
    assert material is not None
    assert material.strategy is not None
    assert material.strategy["decision"] == "HUMAN_ASSISTED"
    assert any("Ravi Menon" in s for s in material.strategy["steps"])


def test_low_or_blocked_jobs_get_no_application(
    session: Session, clock: FixedClock, profile: CandidateProfile
) -> None:
    job = scored_job(session, clock, 90, blocked=True)
    outcome = service(session, clock).prepare(profile, job, [], set())
    assert outcome.decision == StrategyDecision.DO_NOT_APPLY
    assert outcome.application_id is None


def test_guard_findings_keep_the_package_out_of_review(
    session: Session, clock: FixedClock, profile: CandidateProfile, monkeypatch: Any
) -> None:
    real = preparation.build_package

    def with_finding(*args: Any) -> Any:
        materials, _ = real(*args)
        return materials, [{"text": "answer:why", "kind": "UNSUPPORTED_NUMBER", "detail": "15"}]

    monkeypatch.setattr(preparation, "build_package", with_finding)
    job = scored_job(session, clock, 72, blocked=False)
    outcome = service(session, clock).prepare(profile, job, [], set())
    assert outcome.findings == 1
    assert outcome.application_id is not None
    app = ApplicationService(session, clock).get(outcome.application_id)
    assert app.status == ApplicationStatus.MATERIALS_PENDING
