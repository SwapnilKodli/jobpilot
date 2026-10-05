"""Job persistence and lifecycle — the only code that changes ``Job.status``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import Actor, JobStatus
from jobpilot.domain.errors import NotFoundError
from jobpilot.domain.jobs import JobDraft
from jobpilot.domain.state_machine import JOB_MACHINE
from jobpilot.pipeline.dedupe import DedupeDecision, DedupeKind, JobFingerprint, fingerprint
from jobpilot.pipeline.normalize import normalize_company_name
from jobpilot.scoring.models import ScoreResult
from jobpilot.storage.models import Company, Job, JobScore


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
        """Stored listings that could match `fp`: same source id, URL, or company."""
        stmt = select(Job).where(
            ((Job.source == fp.source) & (Job.source_job_id == fp.source_job_id))
            | (Job.company_key == fp.company_key)
            | ((Job.canonical_url == fp.canonical_url) & (Job.canonical_url.is_not(None)))
        )
        return [job_fingerprint(j) for j in self._s.scalars(stmt)]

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

    def record_score(
        self,
        job_id: str,
        result: ScoreResult,
        search_profile_id: str | None = None,
        profile_version_id: str | None = None,
    ) -> JobScore:
        job = self.get(job_id)
        score = JobScore(
            job_id=job.id,
            search_profile_id=search_profile_id,
            profile_version_id=profile_version_id,
            scoring_config_hash=result.config_hash,
            score=result.score,
            blocked=result.blocked,
            reasons=[r.model_dump(mode="json") for r in result.reasons],
            blockers=[b.model_dump(mode="json") for b in result.blockers],
            scored_at=self._clock.now(),
        )
        self._s.add(score)
        if job.status == JobStatus.DISCOVERED:
            self.transition(job.id, JobStatus.SCREENED, Actor.SYSTEM)
        self._s.flush()
        return score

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
