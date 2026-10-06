from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import Actor, EventLevel, JobStatus, RunStatus, RunTrigger, SourceOutcome
from jobpilot.domain.errors import (
    ActorNotPermitted,
    PreconditionFailed,
    SecretNotConfigured,
    TransientSourceError,
)
from jobpilot.observability.metrics import PipelineMetrics, SourceRunMetrics
from jobpilot.pipeline.dedupe import DedupeKind, decide, fingerprint
from jobpilot.scoring.config import ScoringConfig
from jobpilot.scoring.engine import ScoringEngine
from jobpilot.scoring.models import CandidateFacts, ScoringJob, SearchCriteria
from jobpilot.security.redaction import REDACTED
from jobpilot.services.jobs import JobService
from jobpilot.services.runs import RunRecorder
from tests.factories import make_draft


def ingest(jobs: JobService, **kw: object) -> tuple[DedupeKind, str, bool]:
    d = make_draft(**kw)
    fp = fingerprint(d)
    res = jobs.ingest(d, decide(fp, jobs.dedupe_candidates(fp)), None)
    return res.kind, res.job.id, res.content_changed


def test_ingest_new_then_same_then_changed(session: Session, clock: FixedClock) -> None:
    jobs = JobService(session, clock)
    kind, job_id, _ = ingest(jobs)
    assert kind == DedupeKind.NEW
    kind2, job_id2, changed = ingest(jobs)
    assert (kind2, job_id2, changed) == (DedupeKind.SAME_LISTING, job_id, False)
    kind3, _, changed3 = ingest(jobs, description="Now with a description")
    assert kind3 == DedupeKind.SAME_LISTING and changed3
    assert jobs.get(job_id).description == "Now with a description"
    assert jobs.get(job_id).company_ref is not None


def test_possible_duplicates_are_kept_and_flagged(session: Session, clock: FixedClock) -> None:
    jobs = JobService(session, clock)
    _, first, _ = ingest(jobs)
    kind, second, _ = ingest(jobs, source_job_id="1002", job_url="https://x.test/1002")
    assert kind == DedupeKind.POSSIBLE_DUPLICATE
    job = jobs.get(second)
    assert job.is_canonical and job.duplicate_group_id is None
    assert job.possible_duplicate_of == [first]


def test_expired_job_reappears(session: Session, clock: FixedClock) -> None:
    jobs = JobService(session, clock)
    _, job_id, _ = ingest(jobs)
    jobs.transition(job_id, JobStatus.EXPIRED, Actor.SYSTEM)
    assert jobs.get(job_id).closed_at is not None
    ingest(jobs)
    assert jobs.get(job_id).status == JobStatus.DISCOVERED
    assert jobs.get(job_id).closed_at is None


def test_user_only_restore(session: Session, clock: FixedClock) -> None:
    jobs = JobService(session, clock)
    _, job_id, _ = ingest(jobs)
    jobs.transition(job_id, JobStatus.SCREENED, Actor.SYSTEM)
    jobs.transition(job_id, JobStatus.DISMISSED, Actor.SYSTEM)
    with pytest.raises(ActorNotPermitted):
        jobs.transition(job_id, JobStatus.SHORTLISTED, Actor.SYSTEM)
    assert (
        jobs.transition(job_id, JobStatus.SHORTLISTED, Actor.USER).status == JobStatus.SHORTLISTED
    )


def test_record_score_screens_job(session: Session, clock: FixedClock) -> None:
    jobs = JobService(session, clock)
    _, job_id, _ = ingest(jobs)
    result = ScoringEngine(ScoringConfig()).score(
        ScoringJob(title="Software Engineer"), CandidateFacts(), SearchCriteria(), clock.now()
    )
    row = jobs.record_score(job_id, result)
    assert row.score == result.score
    assert row.reasons[0]["factor"] == "role_fit"
    assert jobs.get(job_id).status == JobStatus.SCREENED


# ---------------------------------------------------------------------------- runs


def test_run_lifecycle_and_summary(session: Session, clock: FixedClock) -> None:
    rec = RunRecorder(session, clock)
    run = rec.start("manager", RunTrigger.MANUAL)
    rec.event(run.id, "source.discover.completed", component="source:greenhouse", found=37)
    metrics = PipelineMetrics.from_sources(
        [
            SourceRunMetrics(source="greenhouse", listings_discovered=100, valid_listings=90,
                             rejected=10, new_jobs=60, previously_seen=30),
            SourceRunMetrics(source="adzuna", listings_discovered=43, valid_listings=28,
                             rejected=15, duplicates=20, new_jobs=8, errors=1),
        ]
    )  # fmt: skip
    metrics.jobs_evaluated, metrics.jobs_scored, metrics.high_fit_jobs = 98, 68, 12
    assert (metrics.sources_queried, metrics.listings_discovered, metrics.valid_listings) == (
        2, 143, 118,
    )  # fmt: skip
    assert (metrics.duplicates_removed, metrics.new_jobs, metrics.errors) == (20, 68, 1)
    assert metrics.consistency_issues() == []
    rec.finish(run.id, RunStatus.SUCCEEDED, metrics)
    assert rec.metrics(run.id) == metrics
    events = [e.event for e in run.events]
    assert events == ["run.started", "source.discover.completed", "run.finished"]
    assert [e.seq for e in run.events] == [1, 2, 3]
    with pytest.raises(PreconditionFailed):
        rec.finish(run.id, RunStatus.FAILED)


def test_event_data_is_redacted(session: Session, clock: FixedClock) -> None:
    rec = RunRecorder(session, clock)
    run = rec.start("source:adzuna", RunTrigger.MANUAL)
    event = rec.event(
        run.id,
        "http.request",
        url="https://api.test/x?app_key=leak123&q=py",
        headers={"Authorization": "x"},
    )
    assert "leak123" not in str(event.data)
    assert event.data["headers"] == {"Authorization": REDACTED}


def test_errors_are_classified_and_counted(session: Session, clock: FixedClock) -> None:
    rec = RunRecorder(session, clock)
    run = rec.start("source:adzuna", RunTrigger.SCHEDULED)
    e1 = rec.error(run.id, TransientSourceError("HTTP 429"), attempt=2)
    e2 = rec.error(run.id, SecretNotConfigured("secret 'adzuna/app_key' is not configured"))
    assert (e1.error_type, e1.retryable, e1.attempt, e1.level) == (
        "TransientSourceError", True, 2, EventLevel.ERROR,
    )  # fmt: skip
    assert (e2.error_type, e2.retryable) == ("SecretNotConfigured", False)
    assert run.error_count == 2
    rec.finish(run.id, RunStatus.FAILED)
    session.commit()


def test_child_runs(session: Session, clock: FixedClock) -> None:
    rec = RunRecorder(session, clock)
    parent = rec.start("manager", RunTrigger.MANUAL)
    child = rec.start("source:greenhouse", RunTrigger.MANUAL, parent_run_id=parent.id)
    assert child.parent_run_id == parent.id


def test_metrics_consistency_detects_bad_arithmetic() -> None:
    bad = PipelineMetrics(
        listings_discovered=5, valid_listings=10, high_fit_jobs=3, jobs_scored=4, jobs_evaluated=1
    )
    issues = bad.consistency_issues()
    assert "valid + invalid + out of scope exceeds discovered" in issues
    assert "scored exceeds evaluated" in issues
    assert "high-fit exceeds evaluated" in issues
    skipped = SourceRunMetrics(source="x", outcome=SourceOutcome.SKIPPED)
    assert PipelineMetrics.from_sources([skipped]).consistency_issues() == []
    assert PipelineMetrics.from_sources([skipped]).sources_skipped == 1


def test_timestamps_are_utc(session: Session) -> None:
    rec = RunRecorder(session, FixedClock(datetime(2026, 1, 1, tzinfo=UTC)))
    run = rec.start("m", RunTrigger.MANUAL)
    session.commit()
    session.expire_all()
    assert run.started_at.tzinfo is not None
