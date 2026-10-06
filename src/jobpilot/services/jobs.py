"""Job persistence and lifecycle — the only code that changes ``Job.status``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import Actor, JobStatus
from jobpilot.domain.errors import NotFoundError, PreconditionFailed
from jobpilot.domain.jobs import JobDraft
from jobpilot.domain.state_machine import JOB_MACHINE
from jobpilot.pipeline.dedupe import DedupeDecision, DedupeKind, JobFingerprint, fingerprint
from jobpilot.pipeline.normalize import normalize_company_name
from jobpilot.scoring.models import ScoreResult
from jobpilot.storage.models import Application, Company, Job, JobScore, JobSelection


@dataclass(frozen=True, slots=True)
class IngestResult:
    job: Job
    kind: DedupeKind
    content_changed: bool = False


def job_fingerprint(job: Job) -> JobFingerprint:
    """Rebuild a dedupe fingerprint from a stored job."""
    keys = job.dedupe_keys or {}
    return JobFingerprint(
        source=job.source,
        source_job_id=job.source_job_id,
        company_key=job.company_key,
        title_key=job.title_key,
        canonical_url=job.canonical_url,
        levels=frozenset(keys.get("levels", ())),
        team=keys.get("team"),
        employment_type=job.employment_type,
        cities=frozenset(keys.get("cities", ())),
        remote=bool(keys.get("remote", False)),
        requisition_id=keys.get("requisition_id"),
        job_id=job.id,
        group_id=job.duplicate_group_id,
    )


class JobService:
    def __init__(self, session: Session, clock: Clock) -> None:
        self._s = session
        self._clock = clock

    def get(self, job_id: str) -> Job:
        job = self._s.get(Job, job_id)
        if job is None:
            raise NotFoundError(f"job {job_id} not found")
        return job

    def dedupe_candidates(self, fp: JobFingerprint) -> list[JobFingerprint]:
        """Stored listings that could match `fp`: same source id, URL, or company.

        Reads only the fingerprint columns: loading whole rows (with descriptions) made
        this the hot spot of a run once a company had hundreds of stored jobs.
        """
        conditions = [
            (Job.source == fp.source) & (Job.source_job_id == fp.source_job_id),
            Job.company_key == fp.company_key,
        ]
        if fp.canonical_url is not None:
            conditions.append(Job.canonical_url == fp.canonical_url)
        stmt = select(
            Job.id,
            Job.source,
            Job.source_job_id,
            Job.company_key,
            Job.title_key,
            Job.canonical_url,
            Job.dedupe_keys,
            Job.employment_type,
            Job.duplicate_group_id,
        ).where(or_(*conditions))
        out: list[JobFingerprint] = []
        for row in self._s.execute(stmt):
            keys = row.dedupe_keys or {}
            out.append(
                JobFingerprint(
                    source=row.source,
                    source_job_id=row.source_job_id,
                    company_key=row.company_key,
                    title_key=row.title_key,
                    canonical_url=row.canonical_url,
                    levels=frozenset(keys.get("levels", ())),
                    team=keys.get("team"),
                    employment_type=row.employment_type,
                    cities=frozenset(keys.get("cities", ())),
                    remote=bool(keys.get("remote", False)),
                    requisition_id=keys.get("requisition_id"),
                    job_id=row.id,
                    group_id=row.duplicate_group_id,
                )
            )
        return out

    def ingest(self, draft: JobDraft, decision: DedupeDecision, run_id: str | None) -> IngestResult:
        """Persist a validated draft according to the dedupe decision."""
        now = self._clock.now()
        fp = fingerprint(draft)

        if decision.kind == DedupeKind.SAME_LISTING and decision.match and decision.match.job_id:
            job = self.get(decision.match.job_id)
            new_hash = draft.content_hash()
            changed = new_hash != job.content_hash
            job.last_seen_at = now
            if changed:
                self._apply_draft(job, draft)
                job.content_hash = new_hash
            if job.status == JobStatus.EXPIRED:
                self.transition(job.id, JobStatus.DISCOVERED, Actor.SYSTEM)
            self._s.flush()
            return IngestResult(job, decision.kind, changed)

        job = Job(
            source=draft.source,
            source_job_id=draft.source_job_id,
            company_id=self._company_for(draft.company).id,
            company=draft.company,
            title=draft.title,
            job_url=draft.job_url,
            discovered_at=now,
            last_seen_at=now,
            content_hash=draft.content_hash(),
            first_run_id=run_id,
            canonical_url=fp.canonical_url,
            company_key=fp.company_key,
            title_key=fp.title_key,
            dedupe_keys=fp.keys_json(),
            status=JobStatus.DISCOVERED,
        )
        self._apply_draft(job, draft)
        job.employment_type = fp.employment_type
        if decision.kind == DedupeKind.DUPLICATE:
            job.duplicate_group_id = decision.group_id
            job.is_canonical = False
            if decision.match and decision.match.job_id:
                canonical = self.get(decision.match.job_id)
                if canonical.duplicate_group_id is None:
                    canonical.duplicate_group_id = canonical.id
        elif decision.kind == DedupeKind.POSSIBLE_DUPLICATE:
            job.possible_duplicate_of = [p.job_id for p in decision.possible if p.job_id]
        self._s.add(job)
        self._s.flush()
        return IngestResult(job, decision.kind)

    def transition(
        self, job_id: str, target: JobStatus, actor: Actor, reason: str | None = None
    ) -> Job:
        job = self.get(job_id)
        JOB_MACHINE.check(job.status, target, actor)
        job.status = target
        if target == JobStatus.EXPIRED:
            job.closed_at = self._clock.now()
        elif target == JobStatus.DISCOVERED:
            job.closed_at = None
        self._s.flush()
        return job

    def find_score(
        self,
        job_id: str,
        search_profile_id: str | None,
        profile_version_id: str | None,
        config_hash: str,
    ) -> JobScore | None:
        """The score for exactly this (job, search, profile version, scoring config).
        NULLs compare as equal here, unlike in a SQL UNIQUE constraint."""

        def same(column: Any, value: str | None) -> Any:
            return column.is_(None) if value is None else column == value

        stmt = select(JobScore).where(
            JobScore.job_id == job_id,
            same(JobScore.search_profile_id, search_profile_id),
            same(JobScore.profile_version_id, profile_version_id),
            JobScore.scoring_config_hash == config_hash,
        )
        return self._s.scalars(stmt).first()

    def record_score(
        self,
        job_id: str,
        result: ScoreResult,
        search_profile_id: str | None = None,
        profile_version_id: str | None = None,
    ) -> JobScore:
        """Insert or update the score for this (job, search, profile, config) key."""
        job = self.get(job_id)
        score = self.find_score(job.id, search_profile_id, profile_version_id, result.config_hash)
        if score is None:
            score = JobScore(
                job_id=job.id,
                search_profile_id=search_profile_id,
                profile_version_id=profile_version_id,
                scoring_config_hash=result.config_hash,
            )
            self._s.add(score)
        score.score = result.score
        score.blocked = result.blocked
        score.reasons = [r.model_dump(mode="json") for r in result.reasons]
        score.blockers = [b.model_dump(mode="json") for b in result.blockers]
        score.scored_at = self._clock.now()
        if job.status == JobStatus.DISCOVERED:
            self.transition(job.id, JobStatus.SCREENED, Actor.SYSTEM)
        self._s.flush()
        return score

    def select(
        self, job_id: str, search_profile_id: str, run_id: str | None, score: JobScore, rank: int
    ) -> JobSelection:
        """Shortlist a screened job for a search (SYSTEM action) and record why."""
        job = self.get(job_id)
        if not job.is_canonical:
            raise PreconditionFailed(f"job {job_id} is a duplicate and cannot be selected")
        if score.blocked:
            raise PreconditionFailed(f"job {job_id} is blocked and cannot be selected")
        self.transition(job.id, JobStatus.SHORTLISTED, Actor.SYSTEM)
        selection = JobSelection(
            job_id=job.id,
            search_profile_id=search_profile_id,
            run_id=run_id,
            score_id=score.id,
            score=score.score,
            rank=rank,
            selected_at=self._clock.now(),
        )
        self._s.add(selection)
        self._s.flush()
        return selection

    def pending_selections(self, search_profile_id: str) -> int:
        """Jobs this search shortlisted that are still waiting (no application yet)."""
        stmt = (
            select(func.count(JobSelection.id))
            .join(Job, JobSelection.job_id == Job.id)
            .outerjoin(Application, Application.job_id == Job.id)
            .where(
                JobSelection.search_profile_id == search_profile_id,
                Job.status == JobStatus.SHORTLISTED,
                Application.id.is_(None),
            )
        )
        return int(self._s.scalar(stmt) or 0)

    def by_status(self, status: JobStatus) -> Sequence[Job]:
        return self._s.scalars(select(Job).where(Job.status == status)).all()

    # ------------------------------------------------------------------ internals

    def _company_for(self, name: str) -> Company:
        key = normalize_company_name(name)
        company = self._s.scalars(select(Company).where(Company.normalized_name == key)).first()
        if company is None:
            now = self._clock.now()
            company = Company(name=name, normalized_name=key, created_at=now, updated_at=now)
            self._s.add(company)
            self._s.flush()
        return company

    @staticmethod
    def _apply_draft(job: Job, draft: JobDraft) -> None:
        job.title = draft.title
        job.company = draft.company
        job.location = draft.location
        job.remote_status = draft.remote_status
        job.employment_type = draft.employment_type
        job.experience_min_years = draft.experience_min_years
        job.experience_max_years = draft.experience_max_years
        job.experience_text = draft.experience_text
        if draft.salary:
            job.salary_min = draft.salary.min_amount
            job.salary_max = draft.salary.max_amount
            job.salary_currency = draft.salary.currency
            job.salary_period = draft.salary.period
        job.job_url = draft.job_url
        job.application_url = draft.application_url
        job.company_url = draft.company_url
        job.description = draft.description
        job.skills = list(draft.skills)
        job.qualifications = list(draft.qualifications)
        job.graduation_years = list(draft.graduation_years)
        job.posted_at = draft.posted_at
        job.source_metadata = dict(draft.source_metadata)
