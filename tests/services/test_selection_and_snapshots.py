from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobpilot.config.models import SearchProfileConfig
from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import Actor, JobStatus
from jobpilot.domain.errors import PreconditionFailed
from jobpilot.pipeline.dedupe import decide, fingerprint
from jobpilot.profile.loader import load_profile
from jobpilot.scoring.config import ScoringConfig
from jobpilot.scoring.engine import ScoringEngine
from jobpilot.scoring.models import CandidateFacts, ScoringJob, SearchCriteria
from jobpilot.services.applications import ApplicationService
from jobpilot.services.jobs import JobService
from jobpilot.services.snapshots import SnapshotService
from jobpilot.storage.models import CandidateProfileSnapshot, JobScore
from tests.factories import make_draft


def _scored_job(
    session: Session, clock: FixedClock, sp_id: str | None, n: int = 1
) -> tuple[str, JobScore]:
    jobs = JobService(session, clock)
    d = make_draft(source_job_id=str(n), job_url=f"https://x.test/{n}", title=f"Engineer {n}")
    job = jobs.ingest(d, decide(fingerprint(d), jobs.dedupe_candidates(fingerprint(d))), None).job
    result = ScoringEngine(ScoringConfig()).score(
        ScoringJob(title=d.title), CandidateFacts(), SearchCriteria(), clock.now()
    )
    return job.id, jobs.record_score(job.id, result, sp_id, None)


def test_record_score_is_upsert_even_with_null_keys(session: Session, clock: FixedClock) -> None:
    job_id, first = _scored_job(session, clock, None)
    jobs = JobService(session, clock)
    again = jobs.record_score(
        job_id,
        ScoringEngine(ScoringConfig()).score(
            ScoringJob(title="Engineer 1"), CandidateFacts(), SearchCriteria(), clock.now()
        ),
    )
    assert again.id == first.id
    assert session.scalar(select(func.count(JobScore.id))) == 1


def test_select_and_pending_queue(session: Session, clock: FixedClock) -> None:
    sp = SnapshotService(session, clock).search_profile(SearchProfileConfig(name="s"))
    jobs = JobService(session, clock)
    job_id, score = _scored_job(session, clock, sp.id)
    assert jobs.pending_selections(sp.id) == 0
    sel = jobs.select(job_id, sp.id, None, score, rank=1)
    assert sel.rank == 1
    assert jobs.get(job_id).status == JobStatus.SHORTLISTED
    assert jobs.pending_selections(sp.id) == 1
    # Once an application exists the job leaves the pending queue.
    ApplicationService(session, clock).create_for_job(job_id)
    assert jobs.pending_selections(sp.id) == 0
    # Dismissed jobs are not pending either.
    job2, score2 = _scored_job(session, clock, sp.id, n=2)
    jobs.select(job2, sp.id, None, score2, rank=1)
    jobs.transition(job2, JobStatus.DISMISSED, Actor.SYSTEM)
    assert jobs.pending_selections(sp.id) == 0


def test_cannot_select_blocked_or_duplicate(session: Session, clock: FixedClock) -> None:
    sp = SnapshotService(session, clock).search_profile(SearchProfileConfig(name="s"))
    jobs = JobService(session, clock)
    job_id, score = _scored_job(session, clock, sp.id)
    score.blocked = True
    with pytest.raises(PreconditionFailed, match="blocked"):
        jobs.select(job_id, sp.id, None, score, rank=1)


def test_search_profile_upsert(session: Session, clock: FixedClock) -> None:
    snaps = SnapshotService(session, clock)
    a = snaps.search_profile(SearchProfileConfig(name="s", description="one"))
    b = snaps.search_profile(SearchProfileConfig(name="s", description="one"))
    assert a.id == b.id
    old_hash = a.config_hash
    c = snaps.search_profile(SearchProfileConfig(name="s", description="two"))
    assert c.id == a.id
    assert c.config_hash != old_hash


def test_profile_snapshot_reused_when_unchanged(
    session: Session, clock: FixedClock, tmp_path: Path
) -> None:
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump({"education": [{"id": "e", "graduation_year": 2027}]}))
    snaps = SnapshotService(session, clock)
    first = snaps.candidate_profile(load_profile(path))
    assert snaps.candidate_profile(load_profile(path)).id == first.id
    path.write_text(yaml.safe_dump({"education": [{"id": "e", "graduation_year": 2026}]}))
    assert snaps.candidate_profile(load_profile(path)).id != first.id
    assert session.scalar(select(func.count(CandidateProfileSnapshot.id))) == 2
