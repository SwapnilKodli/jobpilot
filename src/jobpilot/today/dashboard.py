"""Gather today's opportunities from both engines and render the dashboard (read-only)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobpilot.domain.enums import (
    ApplicationStatus,
    JobStatus,
    OutreachMessageStatus,
    ReplyClass,
    TargetStatus,
)
from jobpilot.domain.errors import NotFoundError
from jobpilot.outreach.config import OutreachConfig
from jobpilot.pipeline.normalize import normalize_company_name
from jobpilot.prep.strategy import StrategyDecision
from jobpilot.services.preparation import latest_score
from jobpilot.storage.models import Application, ApplicationAction, ApplicationMaterial, Job
from jobpilot.storage.outreach_models import (
    OutreachEvent,
    OutreachMessage,
    TargetCompany,
    TargetPerson,
)
from jobpilot.today.opportunities import (
    Opportunity,
    OutcomeStats,
    application_value,
    clamp,
    email_value,
    follow_up_value,
    outcome_stats,
    rank,
    short_ref,
)

A = ApplicationStatus
M = OutreachMessageStatus
POSITIVE = {ReplyClass.INTERESTED, ReplyClass.MEETING_REQUEST, ReplyClass.REFERRAL}
NOT_A_REPLY = {ReplyClass.OUT_OF_OFFICE, ReplyClass.AUTOMATED}
ANSWER_WITHIN = timedelta(days=7)


@dataclass(slots=True)
class Dashboard:
    now: datetime
    counts: dict[str, Any] = field(default_factory=dict)
    opportunities: list[Opportunity] = field(default_factory=list)
    stats: OutcomeStats = field(default_factory=OutcomeStats)

    def queue(self) -> list[Opportunity]:
        """Things that need your yes/no (the single approval queue)."""
        return [
            o
            for o in self.opportunities
            if o.action in {"review_application", "review_email", "review_follow_up"}
        ]


# ------------------------------------------------------------------ refs


_KINDS: dict[str, tuple[str, Any]] = {
    "A": ("application", Application),
    "E": ("email", OutreachMessage),
    "T": ("target", TargetCompany),
}


def resolve_ref(session: Session, ref: str) -> tuple[str, str]:
    """'E-3HD9PQ' (or a full id) -> ('email', full id)."""
    ref = ref.strip().upper()
    prefix, _, suffix = ref.partition("-") if "-" in ref else ("", "", ref)
    kinds = [_KINDS[prefix]] if prefix in _KINDS else list(_KINDS.values())
    matches: list[tuple[str, str]] = []
    for kind, model in kinds:
        ids = session.scalars(select(model.id).where(model.id.like(f"%{suffix}"))).all()
        matches += [(kind, i) for i in ids]
    if not matches:
        raise NotFoundError(f"nothing matches {ref!r}")
    if len(matches) > 1:
        raise NotFoundError(f"{ref!r} is ambiguous ({len(matches)} matches); use more characters")
    return matches[0]


# ------------------------------------------------------------------ gather


def _job_score(session: Session, job_id: str) -> float:
    score = latest_score(session, job_id)
    return float(score.score) if score else 0.0


def _strategy(session: Session, app: Application) -> dict[str, Any]:
    material = session.scalars(
        select(ApplicationMaterial)
        .where(ApplicationMaterial.application_id == app.id)
        .order_by(ApplicationMaterial.revision.desc())
    ).first()
    return dict(material.strategy or {}) if material else {}


def _material_findings(session: Session, app: Application) -> list[dict[str, Any]]:
    material = session.scalars(
        select(ApplicationMaterial)
        .where(ApplicationMaterial.application_id == app.id)
        .order_by(ApplicationMaterial.revision.desc())
    ).first()
    return list(material.guard_findings or []) if material else []


def gather(session: Session, now: datetime, config: OutreachConfig) -> Dashboard:
    dash = Dashboard(now=now)
    apps = list(session.scalars(select(Application)))
    messages = list(session.scalars(select(OutreachMessage)))
    targets = {t.id: t for t in session.scalars(select(TargetCompany))}
    people = {p.id: p for p in session.scalars(select(TargetPerson))}
    replies = list(
        session.scalars(
            select(OutreachEvent).where(OutreachEvent.kind == "reply").order_by(OutreachEvent.at)
        )
    )

    applying_at = {normalize_company_name(a.company) for a in apps}
    reaching_at = {
        targets[m.target_company_id].normalized_name
        for m in messages
        if m.status != M.CANCELLED and m.target_company_id in targets
    }

    # --- counts
    app_counts = Counter(a.status for a in apps)
    msg_counts = Counter(m.status for m in messages)
    ready = [m for m in messages if m.status == M.READY_FOR_REVIEW]
    dash.counts = {
        "jobs_new_24h": session.scalar(
            select(func.count(Job.id)).where(Job.discovered_at >= now - timedelta(days=1))
        ),
        "jobs_open": session.scalar(
            select(func.count(Job.id)).where(Job.closed_at.is_(None), Job.is_canonical.is_(True))
        ),
        "jobs_shortlisted": session.scalar(
            select(func.count(Job.id)).where(Job.status == JobStatus.SHORTLISTED)
        ),
        "packages_ready": app_counts[A.READY_FOR_REVIEW],
        "packages_need_fixing": app_counts[A.MATERIALS_PENDING],
        "applications_to_submit": app_counts[A.APPLICATION_OPENED]
        + app_counts[A.BLOCKED_NEEDS_HUMAN],
        "applications_submitted": sum(
            app_counts[s]
            for s in (A.SUBMITTED, A.INTERVIEWING, A.NO_RESPONSE, A.OFFER, A.EMPLOYER_REJECTED)
        ),
        "interviews": app_counts[A.INTERVIEWING] + app_counts[A.OFFER],
        "targets": len(targets),
        "targets_worth_contacting": sum(
            t.target_score >= config.targeting.min_target_score for t in targets.values()
        ),
        "targets_need_contact": sum(
            t.status == TargetStatus.NEEDS_CONTACT for t in targets.values()
        ),
        "briefs": sum(1 for m in messages if m.sequence_step == 0 and m.brief),
        "emails_ready": sum(1 for m in ready if m.sequence_step == 0),
        "follow_ups_ready": sum(1 for m in ready if m.sequence_step > 0),
        "emails_need_rework": msg_counts[M.NEEDS_REWORK],
        "quality_range": (
            (min(m.quality_score for m in ready), max(m.quality_score for m in ready))
            if ready
            else None
        ),
        "emails_sent": msg_counts[M.SENT],
    }

    # --- your results so far (initial emails only)
    reply_class: dict[str, ReplyClass] = {}
    for event in replies:
        kind = ReplyClass(event.data.get("class", "OTHER"))
        if kind not in NOT_A_REPLY:
            reply_class[event.target_person_id] = kind
    dash.stats = outcome_stats(
        [
            (
                f"{m.structure} / {m.brief.get('cta', '?')}",
                m.target_person_id in reply_class,
                reply_class.get(m.target_person_id) in POSITIVE,
            )
            for m in messages
            if m.sequence_step == 0 and m.status == M.SENT
        ]
    )

    # --- opportunities
    opps: list[Opportunity] = []
    for app in apps:
        ref = short_ref("application", app.id)
        score = _job_score(session, app.job_id)
        key = normalize_company_name(app.company)
        if app.status == A.READY_FOR_REVIEW:
            strategy = _strategy(session, app)
            tailored = strategy.get("decision") == StrategyDecision.APPLY_WITH_TAILORED_MATERIALS
            value, why = application_value(
                score, tailored=tailored, also_outreach=key in reaching_at
            )
            decision = strategy.get("decision", "?")
            opps.append(
                Opportunity(
                    ref,
                    "review_application",
                    app.company,
                    f"Review application package: {app.role} ({decision})",
                    value,
                    10 if tailored else 5,
                    tuple(why),
                    (f"jobpilot show {ref}", f"jobpilot approve {ref}"),
                )
            )
        elif app.status == A.MATERIALS_PENDING:
            findings = _material_findings(session, app)
            opps.append(
                Opportunity(
                    ref,
                    "fix_package",
                    app.company,
                    f"Fix package for {app.role}: {len(findings)} claim(s) could not be verified",
                    clamp(0.5 * score),
                    5,
                    tuple(f.get("detail", "") for f in findings[:2]),
                    (f"jobpilot show {ref}",),
                )
            )
        elif app.status in (A.APPLICATION_OPENED, A.BLOCKED_NEEDS_HUMAN):
            action = session.scalars(
                select(ApplicationAction)
                .where(ApplicationAction.application_id == app.id)
                .order_by(ApplicationAction.at.desc())
            ).first()
            handoff = action.handoff_path if action and action.handoff_path else None
            opps.append(
                Opportunity(
                    ref,
                    "submit_application",
                    app.company,
                    f"Finish submitting: {app.role}",
                    clamp(score + 15),
                    10,
                    ("approved and opened; only the final submit is left",)
                    + ((f"handoff: {handoff}",) if handoff else ()),
                    (f"jobpilot done {ref}",),
                )
            )

    for msg in messages:
        target = targets.get(msg.target_company_id)
        person = people.get(msg.target_person_id)
        if target is None or person is None:
            continue
        ref = short_ref("email", msg.id)
        who = f"{person.full_name} ({person.role})"
        if msg.status == M.READY_FOR_REVIEW and msg.sequence_step == 0:
            value, why = email_value(
                target.target_score,
                msg.quality_score,
                also_application=target.normalized_name in applying_at,
            )
            opps.append(
                Opportunity(
                    ref,
                    "review_email",
                    target.name,
                    f"Approve email to {who}",
                    value,
                    2,
                    tuple(why),
                    (f"jobpilot show {ref}", f"jobpilot approve {ref}"),
                )
            )
        elif msg.status == M.READY_FOR_REVIEW:
            value, why = follow_up_value(target.target_score, msg.sequence_step)
            opps.append(
                Opportunity(
                    ref,
                    "review_follow_up",
                    target.name,
                    f"Approve follow-up to {who}",
                    value,
                    1,
                    tuple(why),
                    (f"jobpilot show {ref}", f"jobpilot approve {ref}"),
                )
            )
        elif msg.status == M.APPROVED and msg.prepared_path:
            opps.append(
                Opportunity(
                    ref,
                    "send_prepared",
                    target.name,
                    f"Send the approved email to {who}",
                    90,
                    2,
                    (f"ready in {msg.prepared_path}",),
                    (f"open {msg.prepared_path}", f"jobpilot done {ref}"),
                )
            )

    # Replies you have not answered yet (nothing sent to them since).
    last_sent: dict[str, datetime] = {}
    latest_msg: dict[str, OutreachMessage] = {}
    for m in messages:
        latest_msg[m.target_person_id] = m
        if m.sent_at is not None:
            last_sent[m.target_person_id] = max(
                m.sent_at, last_sent.get(m.target_person_id, m.sent_at)
            )
    for event in replies:
        kind = ReplyClass(event.data.get("class", "OTHER"))
        person = people.get(event.target_person_id)
        if kind in NOT_A_REPLY or kind in {ReplyClass.NOT_INTERESTED, ReplyClass.OPT_OUT}:
            continue
        if person is None or now - event.at > ANSWER_WITHIN:
            continue
        if last_sent.get(person.id, event.at) > event.at:
            continue
        last = latest_msg.get(person.id)
        if last is None:
            continue
        target = targets.get(person.target_company_id)
        opps.append(
            Opportunity(
                short_ref("email", last.id),
                "answer_reply",
                target.name if target else "?",
                f"Answer {person.full_name}: {kind.value.lower().replace('_', ' ')}",
                100 if kind in POSITIVE else 95,
                10,
                (f"replied {event.at:%b %d}", str(event.data.get("matched") or "")),
                ("answer from your mail client",),
            )
        )

    for target in targets.values():
        if (
            target.status == TargetStatus.NEEDS_CONTACT
            and target.target_score >= config.targeting.min_target_score
        ):
            ref = short_ref("target", target.id)
            opps.append(
                Opportunity(
                    ref,
                    "find_contact",
                    target.name,
                    "Find a sourced founder/CTO contact (no email can be drafted without one)",
                    clamp(0.6 * target.target_score),
                    5,
                    tuple(target.rationale[:2]),
                    ("add them to data/outreach/people.yaml (with source URLs)",),
                )
            )

    dash.opportunities = rank(opps)
    return dash


# ------------------------------------------------------------------ render


def render(dash: Dashboard, top: int = 5) -> str:
    c = dash.counts
    q = c.get("quality_range")
    quality = f" (quality {q[0]:.0f}-{q[1]:.0f})" if q else ""
    stats = dash.stats
    lines = [
        f"JobPilot - today ({dash.now:%a %d %b %Y})",
        "",
        f"  Jobs          {c['jobs_new_24h']} new in 24h | {c['jobs_open']} open | "
        f"{c['jobs_shortlisted']} shortlisted",
        f"  Applications  {c['packages_ready']} packages ready for review | "
        f"{c['packages_need_fixing']} need fixing | {c['applications_to_submit']} to submit | "
        f"{c['applications_submitted']} submitted | {c['interviews']} interviewing",
        f"  Outreach      {c['targets_worth_contacting']}/{c['targets']} targets to contact | "
        f"{c['briefs']} briefs | {c['emails_ready']} emails ready{quality} | "
        f"{c['follow_ups_ready']} follow-ups | {c['targets_need_contact']} need a contact",
        f"  Results       {stats.sent} first emails sent | {stats.replied} replied "
        f"({stats.reply_rate:.0%}) | {stats.positive} positive",
        "",
    ]
    best = dash.opportunities[:top]
    if not best:
        lines.append("Nothing needs you right now. Run `jobpilot today` again after discovery.")
        return "\n".join(lines)
    minutes = sum(o.minutes for o in best)
    lines.append(f"Here are the {len(best)} things you should do today (~{minutes} min):")
    for i, o in enumerate(best, start=1):
        lines.append(f" {i}. [{o.ref}] {o.company}: {o.title}")
        lines.append(f"      value {o.value:.0f} | ~{o.minutes} min | " + "; ".join(o.why))
        lines.append("      -> " + "   then   ".join(o.commands))
    rest = len(dash.opportunities) - len(best)
    if rest > 0:
        lines.append("")
        lines.append(f"{rest} more in the queue: jobpilot queue")
    if len(stats.by_variant) > 1:
        lines.append("")
        lines.append("What is working (first emails: replied/sent by structure / CTA):")
        for variant, (sent, replied) in sorted(stats.by_variant.items()):
            lines.append(f"  {replied}/{sent}  {variant}")
    return "\n".join(lines)
