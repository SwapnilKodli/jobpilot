"""Outreach (Engine B) tables. Imported at the end of storage/models.py so they share Base."""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, validates

from jobpilot.domain.enums import Actor, ContactStatus, OutreachMessageStatus, TargetStatus
from jobpilot.domain.errors import IllegalTransition
from jobpilot.domain.ids import new_id
from jobpilot.domain.state_machine import OUTREACH_MESSAGE_MACHINE
from jobpilot.storage.models import Base
from jobpilot.storage.types import enum_column


def _pk() -> Mapped[str]:
    return mapped_column(String(26), primary_key=True, default=new_id)


class TargetCompany(Base):
    """A company worth contacting directly, with a score and the reasons for it."""

    __tablename__ = "target_companies"

    id: Mapped[str] = _pk()
    company_id: Mapped[str | None] = mapped_column(ForeignKey("companies.id"))
    name: Mapped[str] = mapped_column(String(256))
    normalized_name: Mapped[str] = mapped_column(String(256), unique=True)
    website: Mapped[str | None] = mapped_column(String(512))
    industry: Mapped[str | None] = mapped_column(String(256))
    location: Mapped[str | None] = mapped_column(String(256))
    company_size: Mapped[str | None] = mapped_column(String(64))
    stage: Mapped[str | None] = mapped_column(String(64))
    funding: Mapped[str | None] = mapped_column(Text)
    product: Mapped[str | None] = mapped_column(Text)
    technology: Mapped[list[str]] = mapped_column(JSON, default=list)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    target_score: Mapped[float] = mapped_column(Float, default=0)
    rationale: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[TargetStatus] = mapped_column(enum_column(TargetStatus, "target_status"))
    researched_at: Mapped[datetime | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    __table_args__ = (
        CheckConstraint("target_score >= 0 AND target_score <= 100", name="target_score_range"),
    )


class ResearchEvidence(Base):
    """One sourced observation about a company. No source URL, no evidence."""

    __tablename__ = "research_evidence"

    id: Mapped[str] = _pk()
    target_company_id: Mapped[str] = mapped_column(ForeignKey("target_companies.id"))
    kind: Mapped[str] = mapped_column(String(32))  # hiring|product|funding|news|problem|note
    text: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(String(2048))
    source: Mapped[str] = mapped_column(String(64))  # job_board | website | manual | ...
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"))
    observed_at: Mapped[datetime]
    created_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("target_company_id", "kind", "source_url"),
        CheckConstraint("length(source_url) > 0", name="evidence_has_source"),
    )


class TargetPerson(Base):
    """A person at a target company. Emailable only with a sourced address — never guessed."""

    __tablename__ = "target_people"

    id: Mapped[str] = _pk()
    target_company_id: Mapped[str] = mapped_column(ForeignKey("target_companies.id"))
    full_name: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(256))
    email: Mapped[str | None] = mapped_column(String(320))
    email_source_url: Mapped[str | None] = mapped_column(String(2048))
    profile_url: Mapped[str | None] = mapped_column(String(2048))
    source_url: Mapped[str] = mapped_column(String(2048))
    outreach_status: Mapped[ContactStatus] = mapped_column(
        enum_column(ContactStatus, "contact_status")
    )
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    __table_args__ = (
        UniqueConstraint("target_company_id", "full_name"),
        CheckConstraint("email IS NULL OR email_source_url IS NOT NULL", name="email_needs_source"),
    )


class ContactSuppression(Base):
    """Do-not-contact list (opt-outs, bounces, your exclusions). Checked before every send."""

    __tablename__ = "contact_suppressions"

    id: Mapped[str] = _pk()
    value: Mapped[str] = mapped_column(String(320), unique=True)  # email, or @domain
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]


class OutreachCampaign(Base):
    __tablename__ = "outreach_campaigns"

    id: Mapped[str] = _pk()
    name: Mapped[str] = mapped_column(String(128), unique=True)
    strategy: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime]


class OutreachMessage(Base):
    __tablename__ = "outreach_messages"

    id: Mapped[str] = _pk()
    campaign_id: Mapped[str | None] = mapped_column(ForeignKey("outreach_campaigns.id"))
    target_company_id: Mapped[str] = mapped_column(ForeignKey("target_companies.id"))
    target_person_id: Mapped[str] = mapped_column(ForeignKey("target_people.id"))
    parent_message_id: Mapped[str | None] = mapped_column(ForeignKey("outreach_messages.id"))
    sequence_step: Mapped[int] = mapped_column(Integer, default=0)  # 0 = initial email
    structure: Mapped[str] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(256))
    body: Mapped[str] = mapped_column(Text)
    cited_fact_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    cited_evidence_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    brief: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quality_score: Mapped[float] = mapped_column(Float, default=0)
    quality_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[OutreachMessageStatus] = mapped_column(
        enum_column(OutreachMessageStatus, "outreach_message_status")
    )
    scheduled_for: Mapped[datetime | None]
    approved_at: Mapped[datetime | None]
    sent_at: Mapped[datetime | None]
    provider: Mapped[str | None] = mapped_column(String(64))
    provider_message_id: Mapped[str | None] = mapped_column(String(512))
    thread_id: Mapped[str | None] = mapped_column(String(512))
    delivery_status: Mapped[str | None] = mapped_column(String(32))
    prepared_path: Mapped[str | None] = mapped_column(String(1024))
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    __table_args__ = (
        CheckConstraint(
            "sent_at IS NULL OR approved_at IS NOT NULL", name="sent_requires_approval"
        ),
        CheckConstraint(
            "status NOT IN ('APPROVED', 'SENT') OR approved_at IS NOT NULL",
            name="approved_states_have_approval",
        ),
        Index(None, "status"),
        Index(None, "target_person_id"),
    )

    @validates("status")
    def _guard_status(self, _key: str, value: OutreachMessageStatus | str) -> OutreachMessageStatus:
        new = OutreachMessageStatus(value)
        current = cast("OutreachMessageStatus | None", self.status)
        if current is None:
            if new not in OUTREACH_MESSAGE_MACHINE.initial:
                raise IllegalTransition(f"outreach message cannot be created in state {new}")
        elif current != new and not OUTREACH_MESSAGE_MACHINE.is_edge(current, new):
            raise IllegalTransition(f"outreach message: {current} -> {new} is not allowed")
        return new


class OutreachEvent(Base):
    """Append-only history: sent, delivered, bounced, replied, classified, follow-up, ..."""

    __tablename__ = "outreach_events"

    id: Mapped[str] = _pk()
    target_person_id: Mapped[str] = mapped_column(ForeignKey("target_people.id"))
    message_id: Mapped[str | None] = mapped_column(ForeignKey("outreach_messages.id"))
    kind: Mapped[str] = mapped_column(String(32))
    actor: Mapped[Actor] = mapped_column(enum_column(Actor, "outreach_event_actor"))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    at: Mapped[datetime]

    __table_args__ = (Index(None, "target_person_id", "at"),)
