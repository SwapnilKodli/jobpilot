"""Pure Engine B modules: people, research, brief, writer, quality gate, replies, senders."""

from __future__ import annotations

import email
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from jobpilot.domain.enums import Actor, ContactStatus, OutreachMessageStatus, ReplyClass
from jobpilot.domain.errors import ActorNotPermitted, IllegalTransition
from jobpilot.domain.state_machine import OUTREACH_MESSAGE_MACHINE as OMM
from jobpilot.outreach.brief import EvidenceRef, ResearchBrief, build_brief
from jobpilot.outreach.config import OutreachConfig
from jobpilot.outreach.people import ManualPeopleSource, PersonIn, choose_person, role_rank
from jobpilot.outreach.quality import QualityReport, evaluate
from jobpilot.outreach.replies import STATUS_FOR, STOPS_FOLLOW_UPS, classify
from jobpilot.outreach.research import JobSignal, proof_overlap, score_target
from jobpilot.outreach.senders import OutboxSender, OutgoingEmail, SendStatus, SmtpSender
from jobpilot.outreach.writer import EmailDraft, compose_follow_up, compose_initial
from jobpilot.profile.models import CandidateProfile
from tests.conftest import T0
from tests.outreach.conftest import FOUNDER, RECRUITER, evidence

M = OutreachMessageStatus
SIGNAL = EvidenceRef(
    "ev1",
    "hiring",
    "Voxa is hiring a Forward Deployed Engineer (Bengaluru)",
    "https://jobs.example.com/voxa/1",
)


def brief_for(
    profile: CandidateProfile, config: OutreachConfig, person: PersonIn | None = FOUNDER
) -> ResearchBrief:
    return build_brief(
        profile, "Voxa", [SIGNAL], ["voice ai", "forward deployed"], person, config.targeting
    )


def gate(
    profile: CandidateProfile, config: OutreachConfig, draft: EmailDraft, **kw: Any
) -> QualityReport:
    args: dict[str, Any] = {
        "profile": profile,
        "evidence_texts": {"ev1": SIGNAL.text},
        "recipient_names": ["Ravi Menon", "Voxa"],
        "recipient_role_rank": 1,
        "priority_len": 10,
        "overlap": ["voice ai"],
        "previous_bodies": [],
        "config": config.quality,
    }
    return evaluate(draft, **(args | kw))


# ----------------------------------------------------------------------------- people


def test_email_needs_a_published_source() -> None:
    with pytest.raises(ValidationError, match="never guesses"):
        PersonIn(
            full_name="A B", role="CEO", source_url="https://x.example.com", email="a@x.example.com"
        )
    with pytest.raises(ValidationError):
        PersonIn(full_name="A B", role="CEO", source_url="not-a-url")


def test_choose_person_prefers_emailable_then_role() -> None:
    no_email = PersonIn(full_name="Zed Founder", role="Founder", source_url="https://x.example.com")
    priority = OutreachConfig().targeting.person_priority
    assert role_rank("Co-founder & CEO", priority) < role_rank("Recruiter", priority)
    assert role_rank("Barista", priority) == len(priority)
    assert choose_person([RECRUITER, FOUNDER], priority) == FOUNDER
    assert choose_person([no_email, RECRUITER], priority) == RECRUITER
    assert choose_person([], priority) is None


def test_manual_people_source(tmp_path: Path) -> None:
    path = tmp_path / "people.yaml"
    path.write_text(
        "companies:\n  - name: Voxa Inc.\n    people:\n"
        "      - {full_name: Ravi Menon, role: CEO, source_url: 'https://voxa.example.com/team'}\n",
        encoding="utf-8",
    )
    people = ManualPeopleSource(path).people_for("voxa")
    assert [p.full_name for p in people] == ["Ravi Menon"]
    assert ManualPeopleSource(tmp_path / "missing.yaml").people_for("Voxa") == []


# ----------------------------------------------------------------------------- research


def test_overlap_and_target_score(profile: CandidateProfile, config: OutreachConfig) -> None:
    overlap = proof_overlap(profile, ["Voxa", "voice AI", "Forward Deployed Engineer"])
    assert set(overlap) == {"voice ai", "forward deployed"}
    assert proof_overlap(profile, ["Bakery", "pastry chef"]) == []
    job = JobSignal(
        "j1", "Forward Deployed Engineer", "Bengaluru, India", "https://jobs.example.com/1",
        T0, 80, False,
    )  # fmt: skip
    scored = score_target(
        name="Voxa", tags=["startup"], jobs=[job], overlap=overlap,
        evidence=[evidence()], now=T0, config=config.targeting,
    )  # fmt: skip
    assert scored.score == 20 + 16 + 25 + 10 + 10 + 5
    assert any("overlaps" in r for r in scored.rationale)
    cold = score_target(
        name="Bakery", tags=[], jobs=[], overlap=[],
        evidence=[evidence(at=T0 - timedelta(days=60))], now=T0, config=config.targeting,
    )  # fmt: skip
    assert cold.score < config.targeting.min_target_score
    assert any("require_proof_overlap" in r for r in cold.rationale)


# ----------------------------------------------------------------------------- brief


def test_brief_is_insufficient_without_signal_person_email_or_overlap(
    profile: CandidateProfile, config: OutreachConfig
) -> None:
    ok = brief_for(profile, config)
    assert ok.sufficient
    assert ok.structure == "B"
    assert ok.confidence == "high"
    assert ok.proofs[0].id == "pp.voice"
    no_email = PersonIn(full_name="Zed Z", role="CEO", source_url="https://x.example.com")
    assert "no sourced email" in brief_for(profile, config, no_email).insufficiency[0]
    assert "no person" in brief_for(profile, config, None).insufficiency[0]
    bare = build_brief(profile, "Voxa", [], [], FOUNDER, config.targeting)
    assert len(bare.insufficiency) == 3
    assert ok.to_dict()["signal"]["source_url"] == SIGNAL.source_url


# ----------------------------------------------------------------------------- writer + gate


def test_initial_draft_passes_the_gate(profile: CandidateProfile, config: OutreachConfig) -> None:
    draft = compose_initial(profile, brief_for(profile, config), config)
    assert draft.body.startswith("Hi Ravi,")
    assert SIGNAL.text in draft.body
    assert draft.cited_evidence_ids == ("ev1",)
    assert "exp.voice" in draft.cited_fact_ids
    assert draft.body.count("?") == 1
    report = gate(profile, config, draft)
    assert report.blocking == []
    assert report.eligible, report.to_dict()


def test_draft_is_deterministic(profile: CandidateProfile, config: OutreachConfig) -> None:
    b = brief_for(profile, config)
    assert compose_initial(profile, b, config) == compose_initial(profile, b, config)


def test_writer_refuses_an_insufficient_brief(
    profile: CandidateProfile, config: OutreachConfig
) -> None:
    with pytest.raises(ValueError, match="insufficient"):
        compose_initial(profile, brief_for(profile, config, None), config)


def test_gate_blocks_invented_numbers_and_uncited_company_claims(
    profile: CandidateProfile, config: OutreachConfig
) -> None:
    draft = compose_initial(profile, brief_for(profile, config), config)
    padded = replace(draft, body=draft.body.replace("Hi Ravi,", "Hi Ravi, I grew revenue 300%."))
    report = gate(profile, config, padded)
    assert not report.eligible
    assert any("300" in b for b in report.blocking)
    uncited = replace(draft, cited_evidence_ids=())
    assert "company statement without sourced evidence" in gate(profile, config, uncited).blocking


def test_gate_penalises_filler_spam_and_extra_questions(
    profile: CandidateProfile, config: OutreachConfig
) -> None:
    draft = compose_initial(profile, brief_for(profile, config), config)
    noisy = "Hi Ravi, hope this email finds you well? This is FREE!!"
    report = gate(profile, config, replace(draft, body=draft.body.replace("Hi Ravi,", noisy)))
    failed = {c.name for c in report.checks if c.points < c.max_points}
    assert {"no_filler", "spam_risk", "single_cta"} <= failed
    assert not report.eligible


def test_gate_flags_copies_of_sent_email(profile: CandidateProfile, config: OutreachConfig) -> None:
    draft = compose_initial(profile, brief_for(profile, config), config)
    report = gate(profile, config, draft, previous_bodies=[draft.body])
    assert next(c for c in report.checks if c.name == "originality").points == 0


def test_follow_ups_are_short_and_pass(profile: CandidateProfile, config: OutreachConfig) -> None:
    b = brief_for(profile, config)
    for step in (1, 2):
        fu = compose_follow_up(profile, b, "FDE at Voxa", step, config)
        assert fu.subject == "Re: FDE at Voxa"
        assert fu.sequence_step == step
        report = gate(profile, config, fu, is_follow_up=True)
        assert report.eligible, report.to_dict()


# ----------------------------------------------------------------------------- replies


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Please remove me from your list", ReplyClass.OPT_OUT),
        ("I am out of office until Monday", ReplyClass.OUT_OF_OFFICE),
        ("Happy to chat - grab a slot on my calendly", ReplyClass.MEETING_REQUEST),
        ("You should talk to our CTO, looping in Anil", ReplyClass.REFERRAL),
        ("We are not hiring right now, maybe later", ReplyClass.NOT_NOW),
        ("Thanks, but not a fit for us", ReplyClass.NOT_INTERESTED),
        ("Sounds interesting, send me your resume", ReplyClass.INTERESTED),
        ("What stack did you use?", ReplyClass.QUESTION),
        ("ok", ReplyClass.OTHER),
    ],
)
def test_reply_classification(text: str, kind: ReplyClass) -> None:
    result = classify(text)
    assert result.kind == kind
    assert result.next_action


def test_reply_policy() -> None:
    assert STATUS_FOR[ReplyClass.OPT_OUT] == ContactStatus.OPTED_OUT
    assert ReplyClass.OPT_OUT in STOPS_FOLLOW_UPS
    assert ReplyClass.OUT_OF_OFFICE not in STOPS_FOLLOW_UPS


# ----------------------------------------------------------------------------- state machine


def test_only_you_approve_and_nothing_is_sent_unapproved() -> None:
    with pytest.raises(ActorNotPermitted):
        OMM.check(M.READY_FOR_REVIEW, M.APPROVED, Actor.SYSTEM)
    for source in (M.DRAFT, M.NEEDS_REWORK, M.READY_FOR_REVIEW):
        with pytest.raises(IllegalTransition):
            OMM.check(source, M.SENT, Actor.USER)
    with pytest.raises(IllegalTransition):
        OMM.check(M.NEEDS_REWORK, M.READY_FOR_REVIEW, Actor.SYSTEM)
    assert OMM.initial == {M.DRAFT}
    assert OMM.is_terminal(M.SENT)
    assert OMM.is_terminal(M.CANCELLED)
    assert {e.source for e in OMM.edges() if e.target == M.SENT} == {M.APPROVED}


# ----------------------------------------------------------------------------- senders

OUT = OutgoingEmail(
    message_ref="01JABCDEFGHJKMNPQRSTVWXYZ0",
    to_email="ravi@voxa.example.com",
    to_name="Ravi Menon",
    subject="FDE at Voxa",
    body="Hi Ravi,\n\nShort note.\n",
    from_email="asha@example.com",
    from_name="Asha Rao",
)


def test_outbox_writes_eml_and_never_sends(tmp_path: Path) -> None:
    result = OutboxSender(tmp_path).send(OUT)
    assert result.status == SendStatus.PREPARED
    assert result.prepared_path is not None
    path = Path(result.prepared_path)
    msg = email.message_from_bytes(path.read_bytes())
    assert msg["To"] == "Ravi Menon <ravi@voxa.example.com>"
    assert msg["Subject"] == "FDE at Voxa"
    assert path.with_suffix(".mailto.txt").read_text().startswith("mailto:")


class FakeCreds:
    def __init__(self, value: str) -> None:
        self.value = value

    def get(self, name: str) -> str:
        return self.value


class FakeSMTP:
    sent: list[Any] = []

    def __init__(self, host: str, port: int, **_: Any) -> None:
        self.host = host

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        if password != "app-pw-1234":
            raise PermissionError(f"bad password {password}")

    def send_message(self, msg: Any) -> None:
        FakeSMTP.sent.append(msg)


def smtp(password: str) -> SmtpSender:
    return SmtpSender(
        "smtp.example.com", 465, "asha@example.com", "smtp/password",
        FakeCreds(password), FakeSMTP,  # type: ignore[arg-type]
    )  # fmt: skip


def test_smtp_sends_after_login_and_never_reports_the_password() -> None:
    assert smtp("app-pw-1234").send(OUT).status == SendStatus.SENT
    assert FakeSMTP.sent[-1]["To"] == "Ravi Menon <ravi@voxa.example.com>"
    failed = smtp("wrong-secret").send(OUT)
    assert failed.status == SendStatus.FAILED
    assert "wrong-secret" not in failed.model_dump_json()
