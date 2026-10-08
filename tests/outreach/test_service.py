"""OutreachService: research -> draft -> gate -> approve -> send -> follow-up -> reply."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import (
    Actor,
    ContactStatus,
    OutreachMessageStatus,
    ReplyClass,
    TargetStatus,
)
from jobpilot.domain.errors import ActorNotPermitted, IllegalTransition, PreconditionFailed
from jobpilot.outreach.config import OutreachConfig
from jobpilot.outreach.people import PersonIn
from jobpilot.outreach.research import CompanyResearchIn
from jobpilot.outreach.senders import OutboxSender, OutgoingEmail, SendResult, SendStatus
from jobpilot.pipeline.dedupe import decide, fingerprint
from jobpilot.profile.models import CandidateProfile
from jobpilot.services.jobs import JobService
from jobpilot.services.outreach import OutreachService
from jobpilot.sources.base import AutomationLevel
from jobpilot.storage.models import JobScore
from jobpilot.storage.outreach_models import OutreachEvent, OutreachMessage
from tests.factories import make_draft
from tests.outreach.conftest import FOUNDER, VOXA, People

M = OutreachMessageStatus
USER, SYSTEM = Actor.USER, Actor.SYSTEM
FROM = {"from_email": "asha@example.com", "from_name": "Asha Rao"}


class RecordingSender:
    name = "fake"
    automation = AutomationLevel.AUTOMATED

    def __init__(self, status: SendStatus = SendStatus.SENT) -> None:
        self.status = status
        self.sent: list[OutgoingEmail] = []

    def send(self, email: OutgoingEmail) -> SendResult:
        self.sent.append(email)
        return SendResult(
            status=self.status,
            provider=self.name,
            provider_message_id=f"<{len(self.sent)}@fake>",
            detail="ok",
        )


@pytest.fixture
def svc(session: Session, clock: FixedClock, config: OutreachConfig) -> OutreachService:
    return OutreachService(session, clock, config)


@pytest.fixture
def drafted(svc: OutreachService, profile: CandidateProfile) -> OutreachMessage:
    svc.import_manual_research(profile, [VOXA])
    outcomes = svc.draft_initial(profile, People())
    assert [o.result for o in outcomes] == ["drafted"], outcomes
    assert outcomes[0].message_id is not None
    return svc.message(outcomes[0].message_id)


def sent(svc: OutreachService, msg: OutreachMessage) -> OutreachMessage:
    svc.approve(msg.id, USER)
    svc.send(msg.id, RecordingSender(), actor=USER, **FROM)
    return msg


# ----------------------------------------------------------------------------- research


def test_manual_research_creates_a_scored_target(
    svc: OutreachService, profile: CandidateProfile
) -> None:
    [target] = svc.import_manual_research(profile, [VOXA])
    assert target.status == TargetStatus.RESEARCHED
    assert target.target_score >= 50
    assert any("overlaps" in r for r in target.rationale)
    assert len(svc.evidence_for(target.id)) == 2
    svc.import_manual_research(profile, [VOXA])  # idempotent
    assert len(svc.targets()) == 1
    assert len(svc.evidence_for(target.id)) == 2


def test_jobs_become_targets_with_hiring_evidence(
    session: Session, clock: FixedClock, svc: OutreachService, profile: CandidateProfile
) -> None:
    jobs = JobService(session, clock)
    for title, score, blocked in [
        ("Forward Deployed Engineer", 82.0, False),
        ("Staff Voice AI Engineer", 90.0, True),
    ]:
        d = make_draft(company="Voxa", title=title, source_job_id=title)
        fp = fingerprint(d)
        job = jobs.ingest(d, decide(fp, jobs.dedupe_candidates(fp)), run_id=None).job
        session.add(
            JobScore(
                job_id=job.id, scoring_config_hash="h", score=score, blocked=blocked,
                reasons=[], blockers=[], scored_at=clock.now(),
            )
        )  # fmt: skip
    session.flush()
    [target] = svc.research_from_jobs(profile)
    [ev] = svc.evidence_for(target.id)
    assert ev.kind == "hiring"
    assert ev.text.startswith("Voxa is hiring a Forward Deployed Engineer")
    assert ev.job_id is not None
    assert target.target_score > 0


# ----------------------------------------------------------------------------- drafting


def test_draft_lands_in_review_with_a_quality_report(drafted: OutreachMessage) -> None:
    assert drafted.status == M.READY_FOR_REVIEW
    assert drafted.quality_report["eligible"] is True
    assert drafted.quality_score >= 75
    assert drafted.brief["person"]["full_name"] == "Ravi Menon"  # founder over recruiter
    assert drafted.brief["sources"]
    assert drafted.sent_at is None
    assert drafted.approved_at is None


def test_one_contact_per_company_and_no_repeat_drafts(
    svc: OutreachService, profile: CandidateProfile, drafted: OutreachMessage
) -> None:
    assert svc.draft_initial(profile, People()) == []
    assert len(svc.messages()) == 1


def test_no_sourced_email_means_no_draft(svc: OutreachService, profile: CandidateProfile) -> None:
    svc.import_manual_research(profile, [VOXA])
    unsourced = PersonIn(full_name="Ravi Menon", role="CEO", source_url="https://voxa.example.com/")
    [outcome] = svc.draft_initial(profile, People({"Voxa": [unsourced]}))
    assert outcome.result == "skipped"
    assert any("no sourced email" in r for r in outcome.reasons)
    assert svc.messages() == []
    assert svc.targets()[0].status == TargetStatus.NEEDS_CONTACT


def test_no_overlap_means_no_draft(svc: OutreachService, profile: CandidateProfile) -> None:
    bakery = CompanyResearchIn(name="Crumbs", tags=("bakery",), evidence=VOXA.evidence[:0])
    svc.import_manual_research(profile, [bakery])
    assert svc.draft_initial(profile, People({"Crumbs": [FOUNDER]})) == []  # below min score
    assert svc.messages() == []


def test_suppressed_people_are_skipped(svc: OutreachService, profile: CandidateProfile) -> None:
    svc.import_manual_research(profile, [VOXA])
    svc.suppress("@voxa.example.com", "do not contact this company")
    [outcome] = svc.draft_initial(profile, People())
    assert outcome.result == "skipped"
    assert svc.messages() == []


# ----------------------------------------------------------------------------- approval & send


def test_only_you_can_approve(svc: OutreachService, drafted: OutreachMessage) -> None:
    with pytest.raises(ActorNotPermitted):
        svc.approve(drafted.id, SYSTEM)
    with pytest.raises(PreconditionFailed):
        svc.send(drafted.id, RecordingSender(), actor=USER, **FROM)
    assert drafted.status == M.READY_FOR_REVIEW


def test_needs_rework_cannot_be_approved(
    svc: OutreachService, drafted: OutreachMessage, session: Session
) -> None:
    drafted.quality_report = drafted.quality_report | {"eligible": False}
    with pytest.raises(PreconditionFailed, match="quality gate"):
        svc.approve(drafted.id, USER)


def test_approve_then_send(
    svc: OutreachService, drafted: OutreachMessage, session: Session
) -> None:
    sender = RecordingSender()
    svc.approve(drafted.id, USER)
    result = svc.send(drafted.id, sender, actor=USER, **FROM)
    assert result.status == SendStatus.SENT
    assert drafted.status == M.SENT
    assert drafted.sent_at is not None
    assert drafted.approved_at is not None
    assert sender.sent[0].to_email == "ravi@voxa.example.com"
    person = svc.person(drafted.target_person_id)
    assert person.outreach_status == ContactStatus.CONTACTED
    assert svc.target(drafted.target_company_id).status == TargetStatus.CONTACTED
    kinds = [e.kind for e in session.scalars(select(OutreachEvent).order_by(OutreachEvent.at))]
    assert kinds[0] == "drafted"
    assert "status:APPROVED" in kinds
    assert "status:SENT" in kinds


def test_outbox_prepares_and_you_confirm(
    svc: OutreachService, drafted: OutreachMessage, tmp_path: Path
) -> None:
    svc.approve(drafted.id, USER)
    result = svc.send(drafted.id, OutboxSender(tmp_path), actor=USER, **FROM)
    assert result.status == SendStatus.PREPARED
    assert drafted.status == M.APPROVED
    assert drafted.prepared_path is not None
    assert Path(drafted.prepared_path).is_file()
    assert svc.review_queue() == [drafted]
    svc.mark_sent(drafted.id, USER)
    assert drafted.status == M.SENT
    assert svc.review_queue() == []


def test_failed_send_stays_approved(svc: OutreachService, drafted: OutreachMessage) -> None:
    svc.approve(drafted.id, USER)
    svc.send(drafted.id, RecordingSender(SendStatus.FAILED), actor=USER, **FROM)
    assert drafted.status == M.APPROVED
    assert drafted.sent_at is None


def test_database_refuses_sent_without_approval(session: Session, drafted: OutreachMessage) -> None:
    session.commit()
    with pytest.raises(IllegalTransition):
        drafted.status = M.SENT
    session.rollback()
    with pytest.raises(IntegrityError):
        session.execute(text("UPDATE outreach_messages SET sent_at = '2026-10-05T12:00:00+00:00'"))


def test_suppression_after_approval_blocks_the_send(
    svc: OutreachService, drafted: OutreachMessage
) -> None:
    svc.approve(drafted.id, USER)
    svc.suppress("ravi@voxa.example.com", "asked not to be contacted")
    sender = RecordingSender()
    with pytest.raises(PreconditionFailed, match="suppressed"):
        svc.send(drafted.id, sender, actor=USER, **FROM)
    assert sender.sent == []


# ----------------------------------------------------------------------------- follow-ups


def test_follow_up_cadence_then_stop(
    svc: OutreachService, profile: CandidateProfile, clock: FixedClock, drafted: OutreachMessage
) -> None:
    sent(svc, drafted)
    assert svc.generate_due_follow_ups(profile) == []  # day 0
    clock.advance(timedelta(days=3))
    [first] = svc.generate_due_follow_ups(profile)
    assert first.result == "drafted", first
    assert first.message_id is not None
    fu1 = svc.message(first.message_id)
    assert fu1.sequence_step == 1
    assert fu1.parent_message_id == drafted.id
    assert fu1.subject.startswith("Re: ")
    assert svc.generate_due_follow_ups(profile) == []  # one pending at a time
    sender = RecordingSender()
    svc.approve(fu1.id, USER)
    svc.send(fu1.id, sender, actor=USER, **FROM)
    assert sender.sent[0].in_reply_to == drafted.provider_message_id
    clock.advance(timedelta(days=7))
    [second] = svc.generate_due_follow_ups(profile)
    assert second.message_id is not None
    sent(svc, svc.message(second.message_id))
    clock.advance(timedelta(days=30))
    assert svc.generate_due_follow_ups(profile) == []  # stop after the last step
    assert svc.person(drafted.target_person_id).outreach_status == ContactStatus.NO_RESPONSE


# ----------------------------------------------------------------------------- replies


def test_reply_stops_follow_ups(
    svc: OutreachService, profile: CandidateProfile, clock: FixedClock, drafted: OutreachMessage
) -> None:
    sent(svc, drafted)
    clock.advance(timedelta(days=3))
    [due] = svc.generate_due_follow_ups(profile)
    assert due.message_id is not None
    result = svc.record_reply(drafted.target_person_id, "Sounds interesting, send me your CV", USER)
    assert result.kind == ReplyClass.INTERESTED
    assert svc.message(due.message_id).status == M.CANCELLED
    assert svc.person(drafted.target_person_id).outreach_status == ContactStatus.INTERESTED
    clock.advance(timedelta(days=10))
    assert svc.generate_due_follow_ups(profile) == []


def test_opt_out_suppresses_forever(
    svc: OutreachService, profile: CandidateProfile, drafted: OutreachMessage
) -> None:
    sent(svc, drafted)
    svc.record_reply(drafted.target_person_id, "Please stop emailing me", USER)
    assert svc.is_suppressed("Ravi@Voxa.example.com")
    assert svc.person(drafted.target_person_id).outreach_status == ContactStatus.OPTED_OUT
    assert svc.target(drafted.target_company_id).status == TargetStatus.CLOSED
    assert svc.draft_initial(profile, People()) == []


def test_out_of_office_keeps_the_schedule(
    svc: OutreachService, profile: CandidateProfile, clock: FixedClock, drafted: OutreachMessage
) -> None:
    sent(svc, drafted)
    svc.record_reply(drafted.target_person_id, "Automatic reply: out of office", SYSTEM)
    clock.advance(timedelta(days=3))
    assert len(svc.generate_due_follow_ups(profile)) == 1


def test_events_are_append_only(session: Session, drafted: OutreachMessage) -> None:
    with pytest.raises(IntegrityError, match="append-only"):
        session.execute(text("DELETE FROM outreach_events"))
