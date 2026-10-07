"""SQLAlchemy models. See docs/PHASE3_DESIGN.md §3 for the schema rationale.

No table holds credentials (enforced by tests/architecture). Status columns are guarded:
assigning a status that is not an edge of the state machine raises immediately.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, cast

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates

from jobpilot.domain.enums import (
    Actor,
    ApplicationStatus,
    ApprovalStatus,
    EmploymentType,
    EventLevel,
    JobStatus,
    RemoteStatus,
    RunStatus,
    RunTrigger,
    SalaryPeriod,
)
from jobpilot.domain.errors import IllegalTransition
from jobpilot.domain.ids import new_id
from jobpilot.domain.state_machine import APPLICATION_MACHINE, JOB_MACHINE, approval_status
from jobpilot.storage.types import ISODate, UTCDateTime, enum_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {datetime: UTCDateTime(), date: ISODate(), dict[str, Any]: JSON()}


def _pk() -> Mapped[str]:
    return mapped_column(String(26), primary_key=True, default=new_id)


# ----------------------------------------------------------------------------- reference


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[str] = _pk()
    name: Mapped[str] = mapped_column(String(256))
    normalized_name: Mapped[str] = mapped_column(String(256), unique=True)
    website: Mapped[str | None] = mapped_column(String(512))
    careers_url: Mapped[str | None] = mapped_column(String(512))
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    quality_tier: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    jobs: Mapped[list[Job]] = relationship(back_populates="company_ref")

    __table_args__ = (
        CheckConstraint("quality_tier IS NULL OR quality_tier BETWEEN 1 AND 5", name="tier_range"),
    )


class CandidateProfileSnapshot(Base):
    """Immutable snapshot of data/profile/profile.yaml. The YAML stays the source of truth."""

    __tablename__ = "candidate_profiles"

    id: Mapped[str] = _pk()
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    content: Mapped[dict[str, Any]]
    source_path: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime]


class Resume(Base):
    """A resume file (source document). Never the canonical profile."""

    __tablename__ = "resumes"

    id: Mapped[str] = _pk()
    variant_key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(128))
    file_path: Mapped[str] = mapped_column(String(512))
    file_sha256: Mapped[str] = mapped_column(String(64))
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    profile_version_id: Mapped[str | None] = mapped_column(ForeignKey("candidate_profiles.id"))
    derived_from_id: Mapped[str | None] = mapped_column(ForeignKey("resumes.id"))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    is_tailored_draft: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("variant_key", "file_sha256"),
        CheckConstraint("is_tailored_draft = 0 OR job_id IS NOT NULL", name="tailored_needs_job"),
    )


class SearchProfile(Base):
    __tablename__ = "search_profiles"

    id: Mapped[str] = _pk()
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    config: Mapped[dict[str, Any]]
    config_hash: Mapped[str] = mapped_column(String(64))
    schedule: Mapped[str | None] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime]


# ---------------------------------------------------------------------------------- jobs


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = _pk()
    source: Mapped[str] = mapped_column(String(64))
    source_job_id: Mapped[str] = mapped_column(String(256))
    company_id: Mapped[str | None] = mapped_column(ForeignKey("companies.id"))
    company: Mapped[str] = mapped_column(String(256))
    title: Mapped[str] = mapped_column(String(512))
    location: Mapped[str | None] = mapped_column(String(512))
    remote_status: Mapped[RemoteStatus] = mapped_column(
        enum_column(RemoteStatus, "remote_status"), default=RemoteStatus.UNKNOWN
    )
    employment_type: Mapped[EmploymentType] = mapped_column(
        enum_column(EmploymentType, "employment_type"), default=EmploymentType.UNKNOWN
    )
    experience_min_years: Mapped[float | None] = mapped_column(Float)
    experience_max_years: Mapped[float | None] = mapped_column(Float)
    experience_text: Mapped[str | None] = mapped_column(Text)
    salary_min: Mapped[float | None] = mapped_column(Float)
    salary_max: Mapped[float | None] = mapped_column(Float)
    salary_currency: Mapped[str | None] = mapped_column(String(3))
    salary_period: Mapped[SalaryPeriod | None] = mapped_column(
        enum_column(SalaryPeriod, "salary_period")
    )
    job_url: Mapped[str] = mapped_column(String(2048))
    company_url: Mapped[str | None] = mapped_column(String(2048))
    application_url: Mapped[str | None] = mapped_column(String(2048))
    description: Mapped[str | None] = mapped_column(Text)
    skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    qualifications: Mapped[list[str]] = mapped_column(JSON, default=list)
    graduation_years: Mapped[list[int]] = mapped_column(JSON, default=list)
    posted_at: Mapped[datetime | None]
    discovered_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    content_hash: Mapped[str] = mapped_column(String(64))
    source_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    first_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"))
    # --- deduplication
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    company_key: Mapped[str] = mapped_column(String(256))
    title_key: Mapped[str] = mapped_column(String(512))
    dedupe_keys: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    duplicate_group_id: Mapped[str | None] = mapped_column(String(26))
    is_canonical: Mapped[bool] = mapped_column(Boolean, default=True)
    possible_duplicate_of: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[JobStatus] = mapped_column(enum_column(JobStatus, "job_status"))

    company_ref: Mapped[Company | None] = relationship(back_populates="jobs")
    scores: Mapped[list[JobScore]] = relationship(back_populates="job")
    application: Mapped[Application | None] = relationship(back_populates="job")

    __table_args__ = (
        UniqueConstraint("source", "source_job_id"),
        Index(None, "canonical_url"),
        Index(None, "company_key", "title_key"),
        Index(None, "duplicate_group_id"),
        Index(None, "status"),
        CheckConstraint(
            "experience_min_years IS NULL OR experience_max_years IS NULL "
            "OR experience_min_years <= experience_max_years",
            name="experience_range",
        ),
        CheckConstraint(
            "salary_min IS NULL OR salary_max IS NULL OR salary_min <= salary_max",
            name="salary_range",
        ),
    )

    @validates("status")
    def _guard_status(self, _key: str, value: JobStatus | str) -> JobStatus:
        new = JobStatus(value)
        # None while the object is being constructed (cast stops mypy narrowing it away).
        current = cast("JobStatus | None", self.status)
        if current is None:
            if new not in JOB_MACHINE.initial:
                raise IllegalTransition(f"job cannot be created in state {new}")
        elif current != new and not JOB_MACHINE.is_edge(current, new):
            raise IllegalTransition(f"job: {current} -> {new} is not allowed")
        return new


class JobScore(Base):
    __tablename__ = "job_scores"

    id: Mapped[str] = _pk()
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    search_profile_id: Mapped[str | None] = mapped_column(ForeignKey("search_profiles.id"))
    profile_version_id: Mapped[str | None] = mapped_column(ForeignKey("candidate_profiles.id"))
    scoring_config_hash: Mapped[str] = mapped_column(String(64))
    score: Mapped[float] = mapped_column(Float)
    blocked: Mapped[bool] = mapped_column(Boolean)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    blockers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    scored_at: Mapped[datetime]

    job: Mapped[Job] = relationship(back_populates="scores")

    __table_args__ = (
        UniqueConstraint(
            "job_id", "search_profile_id", "profile_version_id", "scoring_config_hash"
        ),
        CheckConstraint("score >= 0 AND score <= 100", name="score_range"),
    )


class JobSelection(Base):
    """A job shortlisted by a search run, with the score and rank that put it there.

    One row per (job, search profile): the selection limit counts these to cap each
    search's pending queue, which is what makes repeated runs idempotent.
    """

    __tablename__ = "job_selections"

    id: Mapped[str] = _pk()
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    search_profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"))
    run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"))
    score_id: Mapped[str] = mapped_column(ForeignKey("job_scores.id"))
    score: Mapped[float] = mapped_column(Float)
    rank: Mapped[int] = mapped_column(Integer)
    selected_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("job_id", "search_profile_id"),
        Index(None, "run_id"),
        CheckConstraint("rank >= 1", name="rank_positive"),
    )


# -------------------------------------------------------------------------- applications


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[str] = _pk()
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), unique=True)
    status: Mapped[ApplicationStatus] = mapped_column(
        enum_column(ApplicationStatus, "application_status")
    )
    company: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(512))
    source: Mapped[str] = mapped_column(String(64))
    application_url: Mapped[str | None] = mapped_column(String(2048))
    approved_material_id: Mapped[str | None] = mapped_column(
        ForeignKey("application_materials.id", use_alter=True)
    )
    approved_at: Mapped[datetime | None]
    opened_at: Mapped[datetime | None]
    submitted_at: Mapped[datetime | None]
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    follow_up_date: Mapped[date | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    job: Mapped[Job] = relationship(back_populates="application")
    materials: Mapped[list[ApplicationMaterial]] = relationship(
        back_populates="application",
        foreign_keys="ApplicationMaterial.application_id",
        order_by="ApplicationMaterial.revision",
    )
    approved_material: Mapped[ApplicationMaterial | None] = relationship(
        foreign_keys=[approved_material_id], post_update=True
    )
    transitions: Mapped[list[ApplicationTransition]] = relationship(
        back_populates="application", order_by="ApplicationTransition.at"
    )

    __table_args__ = (
        # Human approval is a precondition of submission, enforced by the database too.
        CheckConstraint(
            "submitted_at IS NULL OR approved_at IS NOT NULL", name="submitted_requires_approval"
        ),
        CheckConstraint(
            "(approved_at IS NULL) = (approved_material_id IS NULL)",
            name="approval_pins_material",
        ),
        CheckConstraint(
            "status NOT IN ('APPROVED', 'APPLICATION_OPENED', 'BLOCKED_NEEDS_HUMAN', 'SUBMITTED') "
            "OR approved_at IS NOT NULL",
            name="approved_states_have_approval",
        ),
        Index(None, "status"),
    )

    @property
    def approval_status(self) -> ApprovalStatus:
        return approval_status(self.status)

    @validates("status")
    def _guard_status(self, _key: str, value: ApplicationStatus | str) -> ApplicationStatus:
        new = ApplicationStatus(value)
        current = cast("ApplicationStatus | None", self.status)
        if current is None:
            if new not in APPLICATION_MACHINE.initial:
                raise IllegalTransition(f"application cannot be created in state {new}")
        elif current != new and not APPLICATION_MACHINE.is_edge(current, new):
            raise IllegalTransition(f"application: {current} -> {new} is not allowed")
        return new


class ApplicationMaterial(Base):
    """One revision of the reviewable package. Edits add revisions; nothing is overwritten."""

    __tablename__ = "application_materials"

    id: Mapped[str] = _pk()
    application_id: Mapped[str] = mapped_column(ForeignKey("applications.id"))
    revision: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[Actor] = mapped_column(enum_column(Actor, "material_actor"))
    generator: Mapped[str] = mapped_column(String(128))
    resume_id: Mapped[str | None] = mapped_column(ForeignKey("resumes.id"))
    resume_reason: Mapped[str | None] = mapped_column(Text)
    match_explanation: Mapped[str | None] = mapped_column(Text)
    concerns: Mapped[list[str]] = mapped_column(JSON, default=list)
    cover_letter: Mapped[str | None] = mapped_column(Text)
    answers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    recruiter_message: Mapped[str | None] = mapped_column(Text)
    guard_findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    strategy: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime]

    application: Mapped[Application] = relationship(
        back_populates="materials", foreign_keys=[application_id]
    )

    __table_args__ = (
        UniqueConstraint("application_id", "revision"),
        CheckConstraint("revision >= 1", name="revision_positive"),
    )


class ApplicationAction(Base):
    """One attempt to act on an approved application (open, hand off, submit via API).

    Records exactly what the executor did and what is left for you, including any
    CAPTCHA/MFA/verification blocker it stopped at. Append-only in spirit: a retry is a
    new row.
    """

    __tablename__ = "application_actions"

    id: Mapped[str] = _pk()
    application_id: Mapped[str] = mapped_column(ForeignKey("applications.id"))
    executor: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    action_taken: Mapped[str] = mapped_column(Text)
    fields_completed: Mapped[list[str]] = mapped_column(JSON, default=list)
    fields_requiring_input: Mapped[list[str]] = mapped_column(JSON, default=list)
    blockers: Mapped[list[str]] = mapped_column(JSON, default=list)
    next_action: Mapped[str | None] = mapped_column(Text)
    handoff_path: Mapped[str | None] = mapped_column(String(1024))
    at: Mapped[datetime]

    __table_args__ = (Index(None, "application_id", "at"),)


class ApplicationTransition(Base):
    """Append-only audit log of every application state change (SQLite triggers block
    UPDATE and DELETE; see storage/ddl.py)."""

    __tablename__ = "application_transitions"

    id: Mapped[str] = _pk()
    application_id: Mapped[str] = mapped_column(ForeignKey("applications.id"))
    from_status: Mapped[ApplicationStatus | None] = mapped_column(
        enum_column(ApplicationStatus, "transition_from")
    )
    to_status: Mapped[ApplicationStatus] = mapped_column(
        enum_column(ApplicationStatus, "transition_to")
    )
    actor: Mapped[Actor] = mapped_column(enum_column(Actor, "transition_actor"))
    reason: Mapped[str | None] = mapped_column(Text)
    material_id: Mapped[str | None] = mapped_column(ForeignKey("application_materials.id"))
    at: Mapped[datetime]

    application: Mapped[Application] = relationship(back_populates="transitions")

    __table_args__ = (Index(None, "application_id", "at"),)


# --------------------------------------------------------------------------- observability


class AgentRun(Base):
    """One execution of a component (the manager, or a source within a manager run)."""

    __tablename__ = "agent_runs"

    id: Mapped[str] = _pk()
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"))
    component: Mapped[str] = mapped_column(String(128))
    trigger: Mapped[RunTrigger] = mapped_column(enum_column(RunTrigger, "run_trigger"))
    status: Mapped[RunStatus] = mapped_column(enum_column(RunStatus, "run_status"))
    search_profile_id: Mapped[str | None] = mapped_column(ForeignKey("search_profiles.id"))
    config_hash: Mapped[str | None] = mapped_column(String(64))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]

    events: Mapped[list[AgentEvent]] = relationship(back_populates="run", order_by="AgentEvent.seq")

    __table_args__ = (
        Index(None, "started_at"),
        CheckConstraint(
            "(status = 'RUNNING') = (finished_at IS NULL)", name="finished_iff_not_running"
        ),
    )


class AgentEvent(Base):
    """A traceable step within a run. `data` is redacted before it is stored."""

    __tablename__ = "agent_events"

    id: Mapped[str] = _pk()
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"))
    seq: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime]
    level: Mapped[EventLevel] = mapped_column(enum_column(EventLevel, "event_level"))
    component: Mapped[str] = mapped_column(String(128))
    event: Mapped[str] = mapped_column(String(128))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_type: Mapped[str | None] = mapped_column(String(128))
    retryable: Mapped[bool | None] = mapped_column(Boolean)
    attempt: Mapped[int | None] = mapped_column(Integer)

    run: Mapped[AgentRun] = relationship(back_populates="events")

    __table_args__ = (UniqueConstraint("run_id", "seq"), Index(None, "event"))


# Outreach tables live in their own module but must share this metadata.
from jobpilot.storage import outreach_models as _outreach_models  # noqa: E402, F401
