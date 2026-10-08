"""Engine B service — the only code that changes outreach message, target and contact status.

Flow: research (jobs + your notes) -> target score -> one person -> brief -> draft -> quality
gate -> READY_FOR_REVIEW -> you approve -> sender (outbox by default) -> SENT -> replies and
follow-ups. Every message status change is checked against ``OUTREACH_MESSAGE_MACHINE``
(edge + actor) and logged as an append-only ``OutreachEvent``; the ORM and the database
repeat the critical checks (no SENT without approval).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import (
    Actor,
    ContactStatus,
    OutreachMessageStatus,
    ReplyClass,
    TargetStatus,
)
from jobpilot.domain.errors import NotFoundError, PreconditionFailed
from jobpilot.domain.state_machine import OUTREACH_MESSAGE_MACHINE
from jobpilot.outreach.brief import EvidenceRef, ResearchBrief, build_brief
from jobpilot.outreach.config import OutreachConfig
from jobpilot.outreach.people import PeopleSource, PersonIn, choose_person, role_rank
from jobpilot.outreach.quality import QualityReport, evaluate
from jobpilot.outreach.replies import STATUS_FOR, STOPS_FOLLOW_UPS, Classification, classify
from jobpilot.outreach.research import (
    CompanyResearchIn,
    EvidenceIn,
    EvidenceKind,
    JobSignal,
    company_terms,
    hiring_evidence,
    proof_overlap,
    score_target,
)
from jobpilot.outreach.senders import EmailSender, OutgoingEmail, SendResult, SendStatus
from jobpilot.outreach.writer import EmailDraft, compose_follow_up, compose_initial
from jobpilot.pipeline.normalize import normalize_company_name
from jobpilot.profile.models import CandidateProfile
from jobpilot.storage.models import Company, Job, JobScore
from jobpilot.storage.outreach_models import (
    ContactSuppression,
    OutreachEvent,
    OutreachMessage,
    ResearchEvidence,
    TargetCompany,
    TargetPerson,
)

M = OutreachMessageStatus
PENDING = frozenset({M.DRAFT, M.NEEDS_REWORK, M.READY_FOR_REVIEW, M.APPROVED})
WAITING_FOR_REPLY = frozenset({ContactStatus.CONTACTED, ContactStatus.FOLLOW_UP_DUE})
NOT_CONTACTABLE = frozenset(
    {ContactStatus.OPTED_OUT, ContactStatus.BOUNCED, ContactStatus.NEGATIVE}
)
CLOSED_TARGETS = frozenset(
    {TargetStatus.CONTACTED, TargetStatus.CLOSED, TargetStatus.DO_NOT_CONTACT}
)
NO_RESPONSE_AFTER_DAYS = 7


@dataclass(frozen=True, slots=True)
class DraftOutcome:
    company: str
    result: str  # drafted | needs_rework | skipped
    message_id: str | None = None
    score: float | None = None
    reasons: tuple[str, ...] = ()


def _person_in(row: TargetPerson) -> PersonIn:
    return PersonIn(
        full_name=row.full_name,
        role=row.role,
        source_url=row.source_url,
        email=row.email,
        email_source_url=row.email_source_url,
        profile_url=row.profile_url,
    )


class OutreachService:
    def __init__(self, session: Session, clock: Clock, config: OutreachConfig) -> None:
        self._s = session
        self._clock = clock
        self._cfg = config

    # ------------------------------------------------------------------ queries

    def message(self, message_id: str) -> OutreachMessage:
        msg = self._s.get(OutreachMessage, message_id)
        if msg is None:
            raise NotFoundError(f"outreach message {message_id} not found")
        return msg

    def target(self, target_id: str) -> TargetCompany:
        target = self._s.get(TargetCompany, target_id)
        if target is None:
            raise NotFoundError(f"target company {target_id} not found")
        return target

    def person(self, person_id: str) -> TargetPerson:
        person = self._s.get(TargetPerson, person_id)
        if person is None:
            raise NotFoundError(f"person {person_id} not found")
        return person

    def targets(self) -> list[TargetCompany]:
        stmt = select(TargetCompany).order_by(TargetCompany.target_score.desc(), TargetCompany.name)
        return list(self._s.scalars(stmt))

    def evidence_for(self, target_id: str) -> list[ResearchEvidence]:
        stmt = (
            select(ResearchEvidence)
            .where(ResearchEvidence.target_company_id == target_id)
            .order_by(ResearchEvidence.observed_at.desc())
        )
        return list(self._s.scalars(stmt))

    def messages(self, statuses: Sequence[M] | None = None) -> list[OutreachMessage]:
        stmt = select(OutreachMessage).order_by(OutreachMessage.created_at)
        if statuses is not None:
            stmt = stmt.where(OutreachMessage.status.in_(list(statuses)))
        return list(self._s.scalars(stmt))

    def review_queue(self) -> list[OutreachMessage]:
        """Drafts waiting for your decision, plus approved emails you still have to send
        yourself (outbox). Best first."""
        ready = self.messages([M.READY_FOR_REVIEW])
        prepared = [m for m in self.messages([M.APPROVED]) if m.prepared_path]
        return sorted([*ready, *prepared], key=lambda m: -m.quality_score)

    def contact_for(self, company: str) -> str | None:
        """'Name (role)' of the person outreach would go to at `company`, if one is sourced."""
        target = self._s.scalars(
            select(TargetCompany).where(
                TargetCompany.normalized_name == normalize_company_name(company)
            )
        ).first()
        if target is None or target.status in {TargetStatus.CLOSED, TargetStatus.DO_NOT_CONTACT}:
            return None
        rows = self._s.scalars(
            select(TargetPerson).where(
                TargetPerson.target_company_id == target.id, TargetPerson.email.is_not(None)
            )
        ).all()
        people = [
            _person_in(r)
            for r in rows
            if r.outreach_status not in NOT_CONTACTABLE and not self.is_suppressed(r.email)
        ]
        chosen = choose_person(people, self._cfg.targeting.person_priority)
        return f"{chosen.full_name} ({chosen.role})" if chosen else None

    def is_suppressed(self, email: str | None) -> bool:
        if not email:
            return False
        address = email.strip().lower()
        values = [address, "@" + address.rsplit("@", 1)[-1]]
        stmt = select(func.count()).where(ContactSuppression.value.in_(values))
        return bool(self._s.scalar(stmt))

    # ------------------------------------------------------------------ research

    def upsert_target(
        self,
        name: str,
        *,
        website: str | None = None,
        tags: Sequence[str] = (),
        product: str | None = None,
        company_id: str | None = None,
    ) -> TargetCompany:
        key = normalize_company_name(name)
        now = self._clock.now()
        target = self._s.scalars(
            select(TargetCompany).where(TargetCompany.normalized_name == key)
        ).first()
        if target is None:
            target = TargetCompany(
                name=name,
                normalized_name=key,
                status=TargetStatus.NEW,
                created_at=now,
                updated_at=now,
                technology=[],
                tags=[],
                rationale=[],
            )
            self._s.add(target)
        target.website = website or target.website
        target.product = product or target.product
        target.company_id = company_id or target.company_id
        target.tags = list(dict.fromkeys([*(target.tags or []), *tags]))
        target.updated_at = now
        self._s.flush()
        return target

    def add_evidence(self, target: TargetCompany, ev: EvidenceIn) -> ResearchEvidence:
        """Idempotent per (company, kind, source URL); a re-observation refreshes it."""
        row = self._s.scalars(
            select(ResearchEvidence).where(
                ResearchEvidence.target_company_id == target.id,
                ResearchEvidence.kind == ev.kind,
                ResearchEvidence.source_url == ev.source_url,
            )
        ).first()
        if row is None:
            row = ResearchEvidence(
                target_company_id=target.id,
                kind=ev.kind,
                source_url=ev.source_url,
                created_at=self._clock.now(),
            )
            self._s.add(row)
        row.text, row.source, row.job_id, row.observed_at = (
            ev.text,
            ev.source,
            ev.job_id,
            ev.observed_at,
        )
        self._s.flush()
        return row

    def upsert_person(self, target: TargetCompany, person: PersonIn) -> TargetPerson:
        now = self._clock.now()
        row = self._s.scalars(
            select(TargetPerson).where(
                TargetPerson.target_company_id == target.id,
                TargetPerson.full_name == person.full_name,
            )
        ).first()
        if row is None:
            row = TargetPerson(
                target_company_id=target.id,
                full_name=person.full_name,
                outreach_status=ContactStatus.NOT_CONTACTED,
                created_at=now,
            )
            self._s.add(row)
        row.role, row.source_url, row.profile_url = (
            person.role,
            person.source_url,
            person.profile_url,
        )
        row.email, row.email_source_url = person.email, person.email_source_url
        row.updated_at = now
        self._s.flush()
        return row

    def suppress(self, value: str, reason: str) -> None:
        value = value.strip().lower()
        exists = self._s.scalars(
            select(ContactSuppression).where(ContactSuppression.value == value)
        ).first()
        if exists is None:
            self._s.add(
                ContactSuppression(value=value, reason=reason, created_at=self._clock.now())
            )
            self._s.flush()

    def import_manual_research(
        self, profile: CandidateProfile, items: Sequence[CompanyResearchIn]
    ) -> list[TargetCompany]:
        out = []
        for item in items:
            target = self.upsert_target(
                item.name, website=item.website, tags=item.tags, product=item.product
            )
            for ev in item.evidence:
                self.add_evidence(target, ev)
            out.append(self.rescore(profile, target))
        return out

    def research_from_jobs(self, profile: CandidateProfile) -> list[TargetCompany]:
        """Every company with an open, unblocked job scoring >= targeting.min_job_score
        becomes (or refreshes) a target; its best postings become hiring evidence."""
        latest = (
            select(JobScore.job_id, func.max(JobScore.scored_at).label("at"))
            .group_by(JobScore.job_id)
            .subquery()
        )
        stmt = (
            select(Job.company_key)
            .join(JobScore, JobScore.job_id == Job.id)
            .join(
                latest, (latest.c.job_id == JobScore.job_id) & (latest.c.at == JobScore.scored_at)
            )
            .where(
                Job.is_canonical.is_(True),
                Job.closed_at.is_(None),
                JobScore.blocked.is_(False),
                JobScore.score >= self._cfg.targeting.min_job_score,
            )
            .distinct()
        )
        out = []
        for key in self._s.scalars(stmt):
            signals = self._job_signals(key)
            relevant = [j for j in signals if not j.blocked][:3]
            if not relevant:
                continue
            job = self._s.get(Job, relevant[0].job_id)
            assert job is not None
            company = self._s.get(Company, job.company_id) if job.company_id else None
            target = self.upsert_target(
                job.company,
                website=company.website if company else None,
                tags=list(company.tags or []) if company else (),
                company_id=job.company_id,
            )
            for ev in hiring_evidence(job.company, relevant):
                self.add_evidence(target, ev)
            out.append(self.rescore(profile, target))
        return out

    def _job_signals(self, company_key: str) -> list[JobSignal]:
        """Open canonical jobs at a company with their latest score, best first."""
        rows = self._s.execute(
            select(Job, JobScore)
            .join(JobScore, JobScore.job_id == Job.id)
            .where(
                Job.company_key == company_key,
                Job.is_canonical.is_(True),
                Job.closed_at.is_(None),
            )
        ).all()
        latest: dict[str, tuple[Job, JobScore]] = {}
        for job, score in rows:
            if job.id not in latest or score.scored_at > latest[job.id][1].scored_at:
                latest[job.id] = (job, score)
        signals = [
            JobSignal(
                job_id=job.id,
                title=job.title,
                location=job.location,
                job_url=job.job_url,
                last_seen_at=job.last_seen_at,
                score=score.score,
                blocked=score.blocked,
            )
            for job, score in latest.values()
        ]
        return sorted(signals, key=lambda j: (j.blocked, -(j.score or 0), j.title))

    def overlap_for(self, profile: CandidateProfile, target: TargetCompany) -> list[str]:
        notes = [e.text for e in self.evidence_for(target.id)]
        terms = company_terms(
            target.name,
            target.tags or [],
            target.product,
            self._job_signals(target.normalized_name),
            notes,
        )
        return proof_overlap(profile, terms)

    def rescore(self, profile: CandidateProfile, target: TargetCompany) -> TargetCompany:
        evidence = [
            EvidenceIn(
                kind=cast("EvidenceKind", e.kind),
                text=e.text,
                source_url=e.source_url,
                source=e.source,
                observed_at=e.observed_at,
            )
            for e in self.evidence_for(target.id)
        ]
        result = score_target(
            name=target.name,
            tags=target.tags or [],
            jobs=self._job_signals(target.normalized_name),
            overlap=self.overlap_for(profile, target),
            evidence=evidence,
            now=self._clock.now(),
            config=self._cfg.targeting,
        )
        target.target_score = result.score
        target.rationale = result.rationale
        target.researched_at = self._clock.now()
        if target.status == TargetStatus.NEW:
            target.status = TargetStatus.RESEARCHED
        self._s.flush()
        return target

    # ------------------------------------------------------------------ drafting

    def brief_for(
        self, profile: CandidateProfile, target: TargetCompany, people: PeopleSource
    ) -> tuple[ResearchBrief, TargetPerson | None]:
        for p in people.people_for(target.name):
            self.upsert_person(target, p)
        rows = self._s.scalars(
            select(TargetPerson).where(TargetPerson.target_company_id == target.id)
        ).all()
        contactable = {
            r.full_name: r
            for r in rows
            if r.outreach_status not in NOT_CONTACTABLE and not self.is_suppressed(r.email)
        }
        chosen = choose_person(
            [_person_in(r) for r in contactable.values()], self._cfg.targeting.person_priority
        )
        refs = [
            EvidenceRef(id=e.id, kind=e.kind, text=e.text, source_url=e.source_url)
            for e in self.evidence_for(target.id)
        ]
        brief = build_brief(
            profile,
            target.name,
            refs,
            self.overlap_for(profile, target),
            chosen,
            self._cfg.targeting,
        )
        return brief, contactable[chosen.full_name] if chosen else None

    def draft_initial(
        self, profile: CandidateProfile, people: PeopleSource, *, limit: int | None = None
    ) -> list[DraftOutcome]:
        """Draft first emails for the best targets that have a legitimate reason to be
        contacted. Nothing is sent: drafts land in READY_FOR_REVIEW or NEEDS_REWORK."""
        cap = self._cfg.targeting.max_drafts_per_run if limit is None else limit
        stmt = (
            select(TargetCompany)
            .where(
                TargetCompany.target_score >= self._cfg.targeting.min_target_score,
                TargetCompany.status.not_in(list(CLOSED_TARGETS)),
            )
            .order_by(TargetCompany.target_score.desc(), TargetCompany.name)
        )
        outcomes: list[DraftOutcome] = []
        drafted = 0
        for target in self._s.scalars(stmt).all():
            if drafted >= cap:
                break
            if self._cfg.targeting.one_contact_per_company and self._has_thread(target.id):
                continue
            brief, person = self.brief_for(profile, target, people)
            if not brief.sufficient or person is None:
                no_contact = person is None or person.email is None
                target.status = TargetStatus.NEEDS_CONTACT if no_contact else target.status
                outcomes.append(
                    DraftOutcome(target.name, "skipped", reasons=tuple(brief.insufficiency))
                )
                continue
            draft = compose_initial(profile, brief, self._cfg)
            msg = self._create(target, person, draft, brief.to_dict() | {"cta": draft.cta})
            report = self._evaluate(profile, msg, draft, target, person, brief.angle)
            self._apply_report(msg, report)
            target.status = TargetStatus.READY
            drafted += 1
            outcomes.append(self._outcome(target.name, msg, report))
        self._s.flush()
        return outcomes

    def generate_due_follow_ups(self, profile: CandidateProfile) -> list[DraftOutcome]:
        """Day 0 / +3 / +7 (config.cadence), then stop. Only for people who have not
        replied, opted out or bounced; never to a suppressed address."""
        now = self._clock.now()
        days = self._cfg.cadence.follow_up_days
        outcomes: list[DraftOutcome] = []
        initials = self._s.scalars(
            select(OutreachMessage).where(
                OutreachMessage.sequence_step == 0, OutreachMessage.status == M.SENT
            )
        ).all()
        for initial in initials:
            person = self.person(initial.target_person_id)
            target = self.target(initial.target_company_id)
            if person.outreach_status not in WAITING_FOR_REPLY or self.is_suppressed(person.email):
                continue
            thread = self._thread(person.id)
            if any(m.status in PENDING for m in thread):
                continue  # one thing at a time
            sent = [m for m in thread if m.status == M.SENT and m.sent_at is not None]
            last = max(sent, key=lambda m: m.sequence_step)
            assert last.sent_at is not None
            step = last.sequence_step + 1
            if step > len(days):
                if now >= last.sent_at + timedelta(days=NO_RESPONSE_AFTER_DAYS):
                    person.outreach_status = ContactStatus.NO_RESPONSE
                    self._event(
                        person.id, None, "no_response", Actor.SYSTEM, {"after_step": step - 1}
                    )
                continue
            if now < last.sent_at + timedelta(days=days[step - 1]):
                continue
            person.outreach_status = ContactStatus.FOLLOW_UP_DUE
            brief = self._stored_brief(profile, initial.brief, person)
            draft = compose_follow_up(profile, brief, initial.subject, step, self._cfg)
            msg = self._create(
                target, person, draft, initial.brief | {"cta": draft.cta}, parent=last
            )
            report = self._evaluate(
                profile, msg, draft, target, person, brief.angle, follow_up=True
            )
            self._apply_report(msg, report)
            outcomes.append(self._outcome(target.name, msg, report))
        self._s.flush()
        return outcomes

    # ------------------------------------------------------------------ review & sending

    def approve(self, message_id: str, actor: Actor) -> OutreachMessage:
        """Your approval. ``actor`` comes from the user-facing entry point."""
        msg = self.message(message_id)
        if msg.status != M.READY_FOR_REVIEW:
            raise PreconditionFailed(f"message is {msg.status}, not READY_FOR_REVIEW")
        if not (msg.quality_report or {}).get("eligible"):
            raise PreconditionFailed("message did not pass the quality gate")
        self._check_contactable(msg)
        self._transition(msg, M.APPROVED, actor, "approved")
        return msg

    def reject(self, message_id: str, actor: Actor, reason: str = "rejected") -> OutreachMessage:
        msg = self.message(message_id)
        self._transition(msg, M.CANCELLED, actor, reason)
        if msg.sequence_step == 0:
            target = self.target(msg.target_company_id)
            target.status = TargetStatus.RESEARCHED
        return msg

    def send(
        self,
        message_id: str,
        sender: EmailSender,
        *,
        from_email: str,
        from_name: str,
        actor: Actor,
    ) -> SendResult:
        msg = self.message(message_id)
        if msg.status != M.APPROVED or msg.approved_at is None:
            raise PreconditionFailed(f"message is {msg.status}; only APPROVED messages are sent")
        person = self._check_contactable(msg)
        assert person.email is not None
        parent = self.message(msg.parent_message_id) if msg.parent_message_id else None
        result = sender.send(
            OutgoingEmail(
                message_ref=msg.id,
                to_email=person.email,
                to_name=person.full_name,
                subject=msg.subject,
                body=msg.body,
                from_email=from_email,
                from_name=from_name,
                in_reply_to=parent.provider_message_id if parent else None,
            )
        )
        msg.provider = result.provider
        msg.provider_message_id = result.provider_message_id or msg.provider_message_id
        msg.delivery_status = result.status.value
        detail = {"provider": result.provider, "detail": result.detail}
        if result.status == SendStatus.SENT:
            self._transition(msg, M.SENT, actor, result.detail)
            self._after_sent(msg)
        elif result.status == SendStatus.PREPARED:
            msg.prepared_path = result.prepared_path
            self._event(person.id, msg.id, "prepared", actor, detail)
        else:
            self._event(person.id, msg.id, "send_failed", actor, detail)
        self._s.flush()
        return result

    def mark_sent(self, message_id: str, actor: Actor) -> OutreachMessage:
        """You sent it yourself (outbox) — record it so follow-ups and tracking work."""
        msg = self.message(message_id)
        if msg.status != M.APPROVED:
            raise PreconditionFailed(f"message is {msg.status}, not APPROVED")
        self._transition(msg, M.SENT, actor, "sent by you")
        msg.delivery_status = SendStatus.SENT.value
        self._after_sent(msg)
        self._s.flush()
        return msg

    def record_reply(self, person_id: str, text: str, actor: Actor) -> Classification:
        person = self.person(person_id)
        result = classify(text)
        self._event(
            person.id,
            None,
            "reply",
            actor,
            {"class": result.kind.value, "matched": result.matched, "text": text[:4000]},
        )
        person.outreach_status = STATUS_FOR[result.kind]
        person.updated_at = self._clock.now()
        if result.kind in STOPS_FOLLOW_UPS:
            for m in self._thread(person.id):
                if m.status in PENDING and (
                    m.sequence_step > 0 or result.kind == ReplyClass.OPT_OUT
                ):
                    self._transition(m, M.CANCELLED, Actor.SYSTEM, f"reply: {result.kind}")
        if result.kind == ReplyClass.OPT_OUT and person.email:
            self.suppress(person.email, "opted out")
        if person.outreach_status in {ContactStatus.NEGATIVE, ContactStatus.OPTED_OUT}:
            self.target(person.target_company_id).status = TargetStatus.CLOSED
        self._s.flush()
        return result

    # ------------------------------------------------------------------ internals

    def _has_thread(self, target_id: str) -> bool:
        stmt = select(func.count()).where(
            OutreachMessage.target_company_id == target_id, OutreachMessage.status != M.CANCELLED
        )
        return bool(self._s.scalar(stmt))

    def _thread(self, person_id: str) -> list[OutreachMessage]:
        stmt = (
            select(OutreachMessage)
            .where(OutreachMessage.target_person_id == person_id)
            .order_by(OutreachMessage.sequence_step, OutreachMessage.created_at)
        )
        return list(self._s.scalars(stmt))

    def _check_contactable(self, msg: OutreachMessage) -> TargetPerson:
        person = self.person(msg.target_person_id)
        if person.email is None or person.email_source_url is None:
            raise PreconditionFailed(f"{person.full_name} has no sourced email address")
        if self.is_suppressed(person.email) or person.outreach_status in NOT_CONTACTABLE:
            raise PreconditionFailed(f"{person.full_name} must not be contacted (suppressed)")
        if msg.sequence_step > 0 and person.outreach_status not in WAITING_FOR_REPLY:
            raise PreconditionFailed(f"{person.full_name} already replied; no follow-up")
        return person

    def _stored_brief(
        self, profile: CandidateProfile, data: dict[str, Any], person: TargetPerson
    ) -> ResearchBrief:
        ids = set(data.get("proof_ids") or [])
        return ResearchBrief(
            company=str(data.get("company", "")),
            person=_person_in(person),
            signal=None,
            context=[],
            angle=list(data.get("angle") or []),
            proofs=[p for p in profile.usable_proof_points() if p.id in ids],
            structure="follow_up",
            confidence=str(data.get("confidence", "low")),
        )

    def _create(
        self,
        target: TargetCompany,
        person: TargetPerson,
        draft: EmailDraft,
        brief: dict[str, Any],
        *,
        parent: OutreachMessage | None = None,
    ) -> OutreachMessage:
        OUTREACH_MESSAGE_MACHINE.check(None, M.DRAFT, Actor.SYSTEM)
        now = self._clock.now()
        msg = OutreachMessage(
            target_company_id=target.id,
            target_person_id=person.id,
            parent_message_id=parent.id if parent else None,
            sequence_step=draft.sequence_step,
            structure=draft.structure,
            subject=draft.subject,
            body=draft.body,
            cited_fact_ids=list(draft.cited_fact_ids),
            cited_evidence_ids=list(draft.cited_evidence_ids),
            brief=brief,
            status=M.DRAFT,
            created_at=now,
            updated_at=now,
        )
        self._s.add(msg)
        self._s.flush()
        self._event(person.id, msg.id, "drafted", Actor.SYSTEM, {"structure": draft.structure})
        return msg

    def _evaluate(
        self,
        profile: CandidateProfile,
        msg: OutreachMessage,
        draft: EmailDraft,
        target: TargetCompany,
        person: TargetPerson,
        overlap: Sequence[str],
        *,
        follow_up: bool = False,
    ) -> QualityReport:
        previous = self._s.scalars(
            select(OutreachMessage.body).where(
                OutreachMessage.status == M.SENT, OutreachMessage.id != msg.id
            )
        ).all()
        priority = self._cfg.targeting.person_priority
        return evaluate(
            draft,
            profile=profile,
            evidence_texts={e.id: e.text for e in self.evidence_for(target.id)},
            recipient_names=[person.full_name, target.name],
            recipient_role_rank=role_rank(person.role, priority),
            priority_len=len(priority),
            overlap=overlap,
            previous_bodies=previous,
            config=self._cfg.quality,
            is_follow_up=follow_up,
        )

    def _apply_report(self, msg: OutreachMessage, report: QualityReport) -> None:
        msg.quality_score = report.score
        msg.quality_report = report.to_dict()
        target = M.READY_FOR_REVIEW if report.eligible else M.NEEDS_REWORK
        reason = f"quality {report.score:.0f}" + (
            f"; {'; '.join(report.blocking)}" if report.blocking else ""
        )
        self._transition(msg, target, Actor.SYSTEM, reason)

    def _outcome(self, company: str, msg: OutreachMessage, report: QualityReport) -> DraftOutcome:
        weak = [c.name for c in report.checks if c.points < c.max_points]
        return DraftOutcome(
            company,
            "drafted" if report.eligible else "needs_rework",
            msg.id,
            report.score,
            tuple(report.blocking) + tuple(f"weak: {w}" for w in weak),
        )

    def _transition(self, msg: OutreachMessage, new: M, actor: Actor, reason: str) -> None:
        old = msg.status
        OUTREACH_MESSAGE_MACHINE.check(old, new, actor)
        now = self._clock.now()
        if new == M.APPROVED:
            msg.approved_at = now
        elif old == M.APPROVED and new == M.READY_FOR_REVIEW:
            msg.approved_at = None
        if new == M.SENT:
            msg.sent_at = now
        msg.status = new
        msg.updated_at = now
        self._event(
            msg.target_person_id,
            msg.id,
            f"status:{new.value}",
            actor,
            {"from": old.value, "reason": reason},
        )

    def _after_sent(self, msg: OutreachMessage) -> None:
        person = self.person(msg.target_person_id)
        if person.outreach_status in {ContactStatus.NOT_CONTACTED, ContactStatus.FOLLOW_UP_DUE}:
            person.outreach_status = ContactStatus.CONTACTED
        person.updated_at = self._clock.now()
        target = self.target(msg.target_company_id)
        if target.status not in {TargetStatus.CLOSED, TargetStatus.DO_NOT_CONTACT}:
            target.status = TargetStatus.CONTACTED

    def _event(
        self, person_id: str, message_id: str | None, kind: str, actor: Actor, data: dict[str, Any]
    ) -> None:
        self._s.add(
            OutreachEvent(
                target_person_id=person_id,
                message_id=message_id,
                kind=kind,
                actor=actor,
                data=data,
                at=self._clock.now(),
            )
        )
