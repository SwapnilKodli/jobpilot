"""`jobpilot today` and the approval commands (queue, show, approve, reject, done, reply).

This is a user-facing entry point: it is the only place (with cli.py) that acts as
``Actor.USER``. Every approval happens here, one item at a time, after you run a command.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from sqlalchemy.orm import Session

from jobpilot.cli import ExitCode, State, _database, _echo, _fail, _load, _setup_logging
from jobpilot.config.loader import ConfigBundle
from jobpilot.domain.clock import Clock, SystemClock
from jobpilot.domain.enums import Actor, ApplicationStatus
from jobpilot.domain.errors import ConfigError, JobPilotError, NotFoundError
from jobpilot.execution.executors import ExecutorRouter
from jobpilot.orchestrator.manager import Manager
from jobpilot.outreach.config import OutreachConfig, load_outreach_config
from jobpilot.outreach.people import ManualPeopleSource
from jobpilot.outreach.research import load_manual_research
from jobpilot.outreach.senders import EmailSender, OutboxSender, SmtpSender
from jobpilot.profile.loader import load_profile, load_resume_index, resolve_resumes
from jobpilot.profile.models import CandidateProfile, ResumeVariant
from jobpilot.security.secrets import ScopedCredentials
from jobpilot.services.applications import ApplicationService
from jobpilot.services.execution import ApplicationExecutionService
from jobpilot.services.outreach import OutreachService
from jobpilot.services.preparation import PreparationService
from jobpilot.sources.base import AutomationLevel
from jobpilot.sources.http import polite_http_factory
from jobpilot.storage.models import ApplicationMaterial
from jobpilot.today.dashboard import gather, render, resolve_ref
from jobpilot.today.opportunities import Opportunity, short_ref

USER = Actor.USER


@dataclass(frozen=True, slots=True)
class Ctx:
    bundle: ConfigBundle
    outreach: OutreachConfig
    clock: Clock
    state: State

    def data(self, *parts: str) -> Path:
        return self.bundle.path(self.bundle.settings.paths.data_dir).joinpath(*parts)


def _ctx(state: State) -> Ctx:
    bundle = _load(state)
    try:
        outreach = load_outreach_config(
            bundle.path(bundle.settings.paths.config_dir) / "outreach.yaml"
        )
    except (ConfigError, ValidationError) as exc:
        _fail(ExitCode.CONFIG, f"outreach.yaml: {exc}")
    _setup_logging(bundle, verbose=False)
    return Ctx(bundle, outreach, state.deps.clock or SystemClock(), state)


def _profile(ctx: Ctx) -> tuple[CandidateProfile, list[ResumeVariant], set[str]]:
    settings = ctx.bundle.settings
    try:
        profile = load_profile(ctx.bundle.path(settings.paths.profile)).profile
    except (ConfigError, ValidationError) as exc:
        _fail(ExitCode.CONFIG, f"profile: {exc}")
    index_path = ctx.bundle.path(settings.paths.resumes_index)
    if not index_path.is_file():
        return profile, [], set()
    resolved = resolve_resumes(load_resume_index(index_path), index_path.parent)
    variants = [r.variant for r in resolved]
    present = {r.variant.key for r in resolved if r.sha256 is not None}
    return profile, variants, present


def _channel_for(ctx: Ctx) -> Callable[[str], AutomationLevel]:
    registry = ctx.state.deps.registry_factory()
    cache: dict[str, AutomationLevel] = {}

    def channel(source: str) -> AutomationLevel:
        if source not in cache:
            settings = ctx.bundle.sources.sources.get(source)
            try:
                level = (
                    registry.create(source, settings).manifest.application
                    if settings is not None and registry.has(source)
                    else AutomationLevel.MANUAL_ONLY
                )
            except ConfigError:
                level = AutomationLevel.MANUAL_ONLY
            cache[source] = level
        return cache[source]

    return channel


def _sender(ctx: Ctx) -> EmailSender:
    cfg = ctx.outreach.sender
    if cfg.kind == "smtp":
        if not cfg.smtp.username:
            _fail(ExitCode.CONFIG, "outreach.yaml sender.smtp.username is not set")
        provider = ctx.state.deps.secrets_factory(ctx.bundle.settings)
        return SmtpSender(
            cfg.smtp.host,
            cfg.smtp.port,
            cfg.smtp.username,
            cfg.smtp.password_secret,
            ScopedCredentials([cfg.smtp.password_secret], provider),
        )
    return OutboxSender(ctx.data("outbox"))


@contextmanager
def _session(ctx: Ctx) -> Iterator[Session]:
    db_path = ctx.bundle.path(ctx.bundle.settings.database.path)
    with _database(db_path, dry_run=False) as factory, factory() as session:
        try:
            yield session
            session.commit()
        except JobPilotError as exc:
            session.rollback()
            code = ExitCode.NOT_FOUND if isinstance(exc, NotFoundError) else ExitCode.USAGE
            _fail(code, str(exc))


def _min_score(ctx: Ctx) -> float:
    enabled = [sp for sp in ctx.bundle.search_profiles.values() if sp.enabled]
    return min((sp.selection.min_score for sp in enabled), default=65.0)


def _preparation(ctx: Ctx, session: Session) -> PreparationService:
    return PreparationService(
        session,
        ctx.clock,
        channel_for=_channel_for(ctx),
        min_score=_min_score(ctx),
        high_fit=ctx.bundle.scoring.high_fit_threshold,
    )


def _latest_material(session: Session, application_id: str) -> ApplicationMaterial | None:
    return ApplicationService(session, SystemClock()).latest_material(application_id)


# ---------------------------------------------------------------------- commands


def register(app: typer.Typer) -> None:
    @app.command()
    def today(
        context: typer.Context,
        discover: Annotated[
            bool,
            typer.Option("--discover/--no-discover", help="Check job sources first."),
        ] = True,
        top: Annotated[int, typer.Option("--top", "-n", min=1, max=50)] = 5,
        packages: Annotated[
            int, typer.Option(help="Most application packages to prepare in this run.")
        ] = 5,
        output_json: Annotated[bool, typer.Option("--json")] = False,
    ) -> None:
        """Discover, prepare applications, research and draft outreach, then list the few
        things worth your time today. Nothing is sent or submitted."""
        ctx = _ctx(context.obj)
        profile, variants, present = _profile(ctx)
        db_path = ctx.bundle.path(ctx.bundle.settings.database.path)
        if discover:
            names = [n for n, sp in sorted(ctx.bundle.search_profiles.items()) if sp.enabled]
            with _database(db_path, dry_run=False) as factory:
                manager = Manager(
                    ctx.bundle,
                    factory,
                    ctx.state.deps.registry_factory(),
                    ctx.state.deps.secrets_factory(ctx.bundle.settings),
                    http_factory=ctx.state.deps.http_factory
                    or polite_http_factory(ctx.bundle.settings.http),
                    clock=ctx.state.deps.clock,
                    sleep=ctx.state.deps.sleep,
                )
                for name in names:
                    r = manager.run(name)
                    m = r.metrics
                    _echo(
                        f"discovery {name}: {m.listings_discovered} found, {m.new_jobs} new, "
                        f"{m.selected} shortlisted ({r.status.value.lower()})"
                    )
        with _session(ctx) as session:
            outreach = OutreachService(session, ctx.clock, ctx.outreach)
            research_file = ctx.data("outreach", "research.yaml")
            try:
                manual = load_manual_research(research_file)
            except (ConfigError, ValidationError) as exc:
                _fail(ExitCode.CONFIG, f"{research_file}: {exc}")
            outreach.import_manual_research(profile, manual)
            targets = outreach.research_from_jobs(profile)
            try:
                people = ManualPeopleSource(ctx.data("outreach", "people.yaml"))
            except (ConfigError, ValidationError) as exc:
                _fail(ExitCode.CONFIG, f"people.yaml: {exc}")
            drafts = outreach.draft_initial(profile, people)
            follow_ups = outreach.generate_due_follow_ups(profile)
            prepared = _preparation(ctx, session).prepare_pending(
                profile, variants, present, limit=packages, contacts=outreach.contact_for
            )
            session.flush()
            dash = gather(session, ctx.clock.now(), ctx.outreach)
            if output_json:
                typer.echo(
                    json.dumps(
                        {
                            "counts": dash.counts,
                            "opportunities": [_opp(o) for o in dash.opportunities],
                        },
                        indent=2,
                        default=str,
                    )
                )
                return
            ready = sum(1 for p in prepared if p.application_id and not p.findings)
            _echo(
                f"this run: {len(prepared)} jobs considered, {ready} packages ready; "
                f"{len(targets)} companies researched from jobs, {len(manual)} from your notes; "
                f"{sum(d.result == 'drafted' for d in drafts)} emails drafted, "
                f"{sum(d.result == 'needs_rework' for d in drafts)} need rework, "
                f"{sum(d.result == 'skipped' for d in drafts)} skipped; "
                f"{len(follow_ups)} follow-ups due"
            )
            _echo("")
            _echo(render(dash, top))

    @app.command()
    def queue(context: typer.Context) -> None:
        """Everything waiting for your decision, best first."""
        ctx = _ctx(context.obj)
        with _session(ctx) as session:
            dash = gather(session, ctx.clock.now(), ctx.outreach)
            items = dash.queue()
            if not items:
                _echo("Nothing is waiting for your approval.")
                return
            for o in items:
                _echo(f"[{o.ref}] {o.value:>3.0f}  {o.company}: {o.title}  (~{o.minutes} min)")

    @app.command()
    def show(context: typer.Context, ref: str) -> None:
        """Show an application package or an email, with its reasons and checks."""
        ctx = _ctx(context.obj)
        with _session(ctx) as session:
            kind, entity_id = resolve_ref(session, ref)
            if kind == "application":
                _show_application(session, entity_id)
            elif kind == "email":
                _show_email(session, ctx, entity_id)
            else:
                svc = OutreachService(session, ctx.clock, ctx.outreach)
                target = svc.target(entity_id)
                _echo(f"{target.name}  target {target.target_score:.0f}/100  ({target.status})")
                for line in target.rationale:
                    _echo(f"  {line}")
                for ev in svc.evidence_for(target.id):
                    _echo(f"  [{ev.kind}] {ev.text}  <{ev.source_url}>  {ev.observed_at:%Y-%m-%d}")

    @app.command()
    def approve(
        context: typer.Context,
        ref: str,
        execute: Annotated[
            bool,
            typer.Option(
                "--execute/--approve-only",
                help="After approving, open the application / send the email.",
            ),
        ] = True,
    ) -> None:
        """Approve one item. Applications then open with a handoff (you submit); emails go to
        the configured sender (outbox by default: written for you to send)."""
        ctx = _ctx(context.obj)
        profile, _variants, _present = _profile(ctx)
        with _session(ctx) as session:
            kind, entity_id = resolve_ref(session, ref)
            if kind == "application":
                apps = ApplicationService(session, ctx.clock)
                app = apps.approve(entity_id, USER)
                _echo(f"approved {short_ref('application', app.id)}: {app.role} at {app.company}")
                if not execute:
                    return
                material = _latest_material(session, app.id)
                strategy = (material.strategy or {}) if material else {}
                channel = AutomationLevel(strategy.get("channel", AutomationLevel.MANUAL_ONLY))
                router = ExecutorRouter(
                    ctx.data("handoff"), open_browser=ctx.state.deps.open_browser
                )
                ident = profile.identity
                candidate = {
                    k: v
                    for k, v in {
                        "name": ident.full_name,
                        "email": ident.email,
                        "phone": ident.phone,
                        "linkedin": str(ident.links.linkedin) if ident.links.linkedin else None,
                    }.items()
                    if v
                }
                result = ApplicationExecutionService(session, ctx.clock, router).execute(
                    app.id, USER, channel=channel, candidate=candidate
                )
                _echo(f"{result.executor}: {result.action_taken}")
                if result.handoff_path:
                    _echo(f"handoff: {result.handoff_path}")
                if result.next_action:
                    _echo(f"next: {result.next_action}")
            elif kind == "email":
                svc = OutreachService(session, ctx.clock, ctx.outreach)
                msg = svc.approve(entity_id, USER)
                _echo(f"approved {short_ref('email', msg.id)}: {msg.subject}")
                if not execute:
                    return
                ident = profile.identity
                if not ident.email or not ident.full_name:
                    _fail(ExitCode.CONFIG, "profile identity needs full_name and email to send")
                sent = svc.send(
                    msg.id, _sender(ctx), from_email=ident.email, from_name=ident.full_name,
                    actor=USER,
                )  # fmt: skip
                _echo(f"{sent.status.value.lower()}: {sent.detail}")
            else:
                _fail(ExitCode.USAGE, "only applications (A-...) and emails (E-...) are approved")

    @app.command()
    def reject(
        context: typer.Context,
        ref: str,
        reason: Annotated[str, typer.Option("--reason", "-r")] = "not for me",
    ) -> None:
        """Decline an application package or an email draft."""
        ctx = _ctx(context.obj)
        with _session(ctx) as session:
            kind, entity_id = resolve_ref(session, ref)
            if kind == "application":
                ApplicationService(session, ctx.clock).transition(
                    entity_id, ApplicationStatus.USER_REJECTED, USER, reason
                )
            elif kind == "email":
                OutreachService(session, ctx.clock, ctx.outreach).reject(entity_id, USER, reason)
            else:
                _fail(ExitCode.USAGE, "only applications and emails can be rejected")
            _echo(f"rejected {ref.upper()}")

    @app.command()
    def done(context: typer.Context, ref: str) -> None:
        """You submitted the application / sent the email yourself: record it."""
        ctx = _ctx(context.obj)
        with _session(ctx) as session:
            kind, entity_id = resolve_ref(session, ref)
            if kind == "application":
                router = ExecutorRouter(ctx.data("handoff"), open_browser=False)
                ApplicationExecutionService(session, ctx.clock, router).mark_submitted(
                    entity_id, USER
                )
                _echo(f"recorded {ref.upper()} as submitted")
            elif kind == "email":
                OutreachService(session, ctx.clock, ctx.outreach).mark_sent(entity_id, USER)
                _echo(f"recorded {ref.upper()} as sent; follow-ups are scheduled")
            else:
                _fail(ExitCode.USAGE, "only applications and emails can be marked done")

    @app.command()
    def reply(
        context: typer.Context,
        ref: str,
        text: Annotated[str, typer.Option("--text", "-t", help="Their reply (paste it).")],
    ) -> None:
        """Record a reply to an email thread; follow-ups stop, opt-outs are suppressed."""
        ctx = _ctx(context.obj)
        with _session(ctx) as session:
            kind, entity_id = resolve_ref(session, ref)
            if kind != "email":
                _fail(ExitCode.USAGE, "use the email ref (E-...) of the thread they replied to")
            svc = OutreachService(session, ctx.clock, ctx.outreach)
            msg = svc.message(entity_id)
            result = svc.record_reply(msg.target_person_id, text, USER)
            _echo(f"classified as {result.kind.value}")
            _echo(f"next: {result.next_action}")


def _opp(o: Opportunity) -> dict[str, Any]:
    return {
        "ref": o.ref, "action": o.action, "company": o.company, "title": o.title,
        "value": o.value, "minutes": o.minutes, "why": list(o.why), "commands": list(o.commands),
    }  # fmt: skip


def _show_application(session: Session, application_id: str) -> None:
    app = ApplicationService(session, SystemClock()).get(application_id)
    material = _latest_material(session, app.id)
    _echo(f"{short_ref('application', app.id)}  {app.role} at {app.company}  [{app.status}]")
    _echo(f"apply at: {app.application_url or '-'}")
    if material is None:
        return
    strategy = material.strategy or {}
    _echo(f"recommendation: {strategy.get('decision', '?')} via {strategy.get('channel', '?')}")
    for r in strategy.get("reasons", []):
        _echo(f"  + {r}")
    for c in strategy.get("concerns", []):
        _echo(f"  - {c}")
    resume = strategy.get("resume")
    if resume:
        _echo(f"resume: {resume['label']} ({resume['file']}) - {resume['reason']}")
    for i, step in enumerate(strategy.get("steps", []), start=1):
        _echo(f"  {i}. {step}")
    if material.guard_findings:
        _echo("")
        _echo("NOT READY - these claims could not be verified:")
        for f in material.guard_findings:
            _echo(f"  ! {f.get('text')}: {f.get('detail')}")
    for answer in material.answers or []:
        _echo("")
        _echo(f"Q: {answer['question']}")
        _echo(f"A: {answer['answer']}")
    if material.recruiter_message:
        _echo("")
        _echo("Recruiter message:")
        _echo(material.recruiter_message)
    if material.cover_letter:
        _echo("")
        _echo("Cover letter:")
        _echo(material.cover_letter)


def _show_email(session: Session, ctx: Ctx, message_id: str) -> None:
    svc = OutreachService(session, ctx.clock, ctx.outreach)
    msg = svc.message(message_id)
    person = svc.person(msg.target_person_id)
    target = svc.target(msg.target_company_id)
    _echo(f"{short_ref('email', msg.id)}  [{msg.status}]  structure {msg.structure}")
    _echo(f"To: {person.full_name} <{person.email}>  ({person.role}, {target.name})")
    _echo(f"   email source: {person.email_source_url}")
    _echo(f"Subject: {msg.subject}")
    _echo("")
    _echo(msg.body.rstrip())
    _echo("")
    report = msg.quality_report or {}
    _echo(
        f"quality {msg.quality_score:.0f}/100 ({'passes' if report.get('eligible') else 'FAILS'})"
    )
    for check in report.get("checks", []):
        mark = "ok" if check["points"] >= check["max_points"] else "--"
        _echo(f"  {mark} {check['name']}: {check['detail']}")
    for b in report.get("blocking", []):
        _echo(f"  !! {b}")
    brief = msg.brief or {}
    sources = brief.get("sources") or []
    if sources:
        _echo("sources:")
        for url in sources:
            _echo(f"  {url}")
