"""The Manager: a deterministic orchestrator, not an agent.

    search profile -> plan sources -> discover (per source, isolated)
      -> normalize -> enrich -> validate -> deduplicate -> persist
      -> score -> select -> metrics -> run/event audit

The Manager knows nothing about any particular job board. Sources do discovery and
normalization; pure modules do enrichment, validation, deduplication, scoring and
ranking; services own every state change. The Manager sequences them, isolates
failures, and records what happened.

Transactions: a normal run commits after each source, so one source failing cannot
roll back another's results. A dry run never commits and rolls everything back at the
end — nothing it does reaches the database.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from jobpilot.config.hashing import content_hash, model_hash
from jobpilot.config.loader import ConfigBundle
from jobpilot.config.models import CompanyEntry, SearchProfileConfig, SourceSettings
from jobpilot.domain.clock import Clock, SystemClock
from jobpilot.domain.enums import (
    Actor,
    EventLevel,
    JobStatus,
    RunStatus,
    RunTrigger,
    SourceOutcome,
)
from jobpilot.domain.errors import ConfigError
from jobpilot.observability.logging import correlation_context, get_logger, new_run_id, run_context
from jobpilot.observability.metrics import PipelineMetrics, SourceRunMetrics
from jobpilot.orchestrator.adapters import discovery_query, scoring_job
from jobpilot.orchestrator.executor import ExecutionLimits, SourceExecutor
from jobpilot.orchestrator.http import no_http
from jobpilot.orchestrator.selection import Candidate, rank, slots
from jobpilot.pipeline.dedupe import DedupeKind, decide, fingerprint
from jobpilot.pipeline.enrich import enrich
from jobpilot.pipeline.scope import title_in_scope
from jobpilot.pipeline.validate import Severity, is_valid, validate_draft
from jobpilot.profile.loader import LoadedProfile, load_profile
from jobpilot.scoring.engine import ScoringEngine
from jobpilot.scoring.models import CandidateFacts, SearchCriteria
from jobpilot.security.redaction import REDACTOR
from jobpilot.security.secrets import SecretProvider
from jobpilot.services.jobs import JobService
from jobpilot.services.runs import RunRecorder
from jobpilot.services.snapshots import SnapshotService
from jobpilot.sources.base import HttpClient, JobSource, RawListing, SourceManifest
from jobpilot.sources.registry import SourceRegistry, build_context

HttpFactory = Callable[[SourceManifest, SourceSettings], HttpClient]


class SelectedJob(BaseModel):
    model_config = ConfigDict(frozen=True)

    job_id: str
    rank: int
    score: float
    title: str
    company: str
    source: str
    url: str | None = None


class RunResult(BaseModel):
    """Structured outcome of one run. Rendering for humans is in orchestrator.summary."""

    run_id: str
    search_profile: str
    status: RunStatus
    dry_run: bool
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    metrics: PipelineMetrics
    selected: list[SelectedJob] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True, slots=True)
class PlannedSource:
    key: str
    settings: SourceSettings | None
    source: JobSource | None = None
    skip_reason: str | None = None
    init_error: str | None = None


class Manager:
    def __init__(
        self,
        config: ConfigBundle,
        session_factory: sessionmaker[Session],
        registry: SourceRegistry,
        secrets: SecretProvider,
        *,
        http_factory: HttpFactory = no_http,
        clock: Clock | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.session_factory = session_factory
        self.registry = registry
        self.secrets = secrets
        self.http_factory = http_factory
        self.clock = clock or SystemClock()
        self.sleep = sleep
        self.log = get_logger("jobpilot.orchestrator")

    # ----------------------------------------------------------------- public

    def run(
        self,
        search_profile: str,
        *,
        dry_run: bool = False,
        trigger: RunTrigger = RunTrigger.MANUAL,
    ) -> RunResult:
        """Run one search. Raises ConfigError for problems found before any work starts."""
        search = self.config.search_profiles.get(search_profile)
        if search is None:
            known = ", ".join(sorted(self.config.search_profiles)) or "none"
            raise ConfigError(f"unknown search profile {search_profile!r} (known: {known})")
        loaded = self._load_profile()
        run_id = new_run_id()
        with run_context(run_id, search_profile=search.name, dry_run=dry_run):
            session = self.session_factory()
            try:
                return _Run(self, session, search, loaded, run_id, dry_run, trigger).execute()
            finally:
                if dry_run:
                    session.rollback()
                session.close()

    def plan(self, search: SearchProfileConfig) -> list[PlannedSource]:
        """Which sources this search will use, and why any are skipped.

        A search that lists no sources uses every enabled one. Sources it lists
        explicitly are reported even when they can't run, so nothing is silently dropped.
        """
        configured = self.config.sources.sources
        if search.sources:
            keys = list(dict.fromkeys(search.sources))
        else:
            keys = sorted(k for k, s in configured.items() if s.enabled)
        plan: list[PlannedSource] = []
        for key in keys:
            settings = configured.get(key)
            if settings is None:
                plan.append(PlannedSource(key, None, skip_reason="not listed in sources.yaml"))
            elif not settings.enabled:
                plan.append(PlannedSource(key, settings, skip_reason="disabled in sources.yaml"))
            elif not self.registry.has(key):
                plan.append(
                    PlannedSource(key, settings, skip_reason="no connector implemented yet")
                )
            else:
                try:
                    plan.append(PlannedSource(key, settings, self.registry.create(key, settings)))
                except Exception as exc:
                    plan.append(
                        PlannedSource(key, settings, init_error=f"{type(exc).__name__}: {exc}")
                    )
        return plan

    # --------------------------------------------------------------- internals

    def _load_profile(self) -> LoadedProfile | None:
        path: Path = self.config.path(self.config.settings.paths.profile)
        if not path.is_file():
            return None
        return load_profile(path)  # ConfigError/ValidationError propagate: fix the profile


class _Run:
    """State and steps of a single run."""

    def __init__(
        self,
        manager: Manager,
        session: Session,
        search: SearchProfileConfig,
        loaded: LoadedProfile | None,
        run_id: str,
        dry_run: bool,
        trigger: RunTrigger,
    ) -> None:
        self.m = manager
        self.s = session
        self.search = search
        self.loaded = loaded
        self.run_id = run_id
        self.dry_run = dry_run
        self.trigger = trigger
        self.clock = manager.clock
        self.settings = manager.config.settings
        self.scoring_cfg = manager.config.scoring
        self.jobs = JobService(session, self.clock)
        self.recorder = RunRecorder(session, self.clock)
        self.warnings: list[str] = []
        self.seen: dict[str, str] = {}  # job_id -> source key, in discovery order
        self.created: set[str] = set()  # job ids created during this run
        self.changed: set[str] = set()  # job ids whose content changed this run
        self.search_profile_id = ""
        self.profile_version_id: str | None = None

    # ------------------------------------------------------------- top level

    def execute(self) -> RunResult:
        started_at = self.clock.now()
        t0 = time.perf_counter()
        metrics = PipelineMetrics()
        selected: list[SelectedJob] = []
        try:
            self._begin()
            per_source = [self._run_source(p) for p in self.m.plan(self.search)]
            metrics = PipelineMetrics.from_sources(per_source)
            selected = self._score_and_select(metrics)
            status = self._status(per_source)
            for issue in metrics.consistency_issues():
                self.warnings.append(f"metrics: {issue}")
            duration = round(time.perf_counter() - t0, 3)
            self.recorder.finish(self.run_id, status, metrics)
            self._event(
                "run.completed",
                status=status.value,
                duration_seconds=duration,
                discovered=metrics.listings_discovered,
                new=metrics.new_jobs,
                selected=metrics.selected,
            )
            self._checkpoint()
            return self._result(status, started_at, duration, metrics, selected)
        except Exception as exc:
            duration = round(time.perf_counter() - t0, 3)
            error = REDACTOR.redact_text(f"{type(exc).__name__}: {exc}")
            self.m.log.exception("run.failed", error_type=type(exc).__name__)
            self._record_run_failure(error, metrics)
            return self._result(RunStatus.FAILED, started_at, duration, metrics, [], error)

    def _begin(self) -> None:
        snaps = SnapshotService(self.s, self.clock)
        self.search_profile_id = snaps.search_profile(self.search).id
        if self.loaded is not None:
            self.profile_version_id = snaps.candidate_profile(self.loaded).id
        else:
            self.warnings.append(
                "no candidate profile found; scoring uses only the search profile "
                f"(create {self.settings.paths.profile})"
            )
        cfg = self.m.config
        run_hash = content_hash(
            {
                "search_profile": model_hash(self.search),
                "scoring": cfg.scoring.config_hash,
                "sources": model_hash(cfg.sources),
                "orchestrator": model_hash(self.settings.orchestrator),
                "profile": self.loaded.content_hash if self.loaded else None,
            }
        )
        self.recorder.start(
            "manager",
            self.trigger,
            run_id=self.run_id,
            search_profile_id=self.search_profile_id,
            config_hash=run_hash,
        )
        self._event("run.started", dry_run=self.dry_run, search_profile=self.search.name)
        for warning in self.warnings:
            self._event("run.warning", level=EventLevel.WARNING, message=warning)
        self._checkpoint()

    # ---------------------------------------------------------------- sources

    def _run_source(self, planned: PlannedSource) -> SourceRunMetrics:
        key = planned.key
        component = f"source:{key}"
        if planned.skip_reason or planned.source is None:
            reason = planned.skip_reason or "could not be initialised"
            outcome = SourceOutcome.FAILED if planned.init_error else SourceOutcome.SKIPPED
            self._event(
                "source.skipped" if outcome == SourceOutcome.SKIPPED else "source.failed",
                level=EventLevel.INFO if outcome == SourceOutcome.SKIPPED else EventLevel.ERROR,
                component=component,
                source=key,
                status=outcome.value,
                reason=planned.init_error or reason,
            )
            return SourceRunMetrics(
                source=key,
                outcome=outcome,
                skip_reason=None if planned.init_error else reason,
                error=planned.init_error,
                errors=1 if planned.init_error else 0,
            )

        source = planned.source
        settings = planned.settings or SourceSettings(enabled=True)
        manifest = source.manifest
        t0 = time.perf_counter()
        child = self.recorder.start(
            component,
            self.trigger,
            parent_run_id=self.run_id,
            search_profile_id=self.search_profile_id,
        )
        self._checkpoint()

        def sink(event: str, *, level: EventLevel = EventLevel.INFO, **data: Any) -> None:
            self._event(event, level=level, run_id=child.id, component=component, **data)

        sink("source.started", source=key)
        orch = self.settings.orchestrator
        limits = ExecutionLimits(
            timeout_seconds=settings.timeout_seconds or orch.source_timeout_seconds,
            max_attempts=settings.max_attempts or orch.retry.max_attempts,
            max_results=settings.max_results or orch.max_results_per_source,
            retry=orch.retry,
        )
        query = discovery_query(
            self.search,
            self.scoring_cfg,
            self._target_companies(),
            self.loaded.profile if self.loaded else None,
            limits.max_results,
        )
        ctx = build_context(
            source,
            run_id=self.run_id,
            http=self.m.http_factory(manifest, settings),
            secrets=self.m.secrets,
            clock=self.clock,
            notify=sink,
        )
        try:
            execution = SourceExecutor(self.clock, self.m.sleep, sink).execute(
                source, query, ctx, limits
            )
        finally:
            close = getattr(ctx.http, "close", None)
            if callable(close):
                close()
        metrics = SourceRunMetrics(
            source=key,
            display_name=manifest.display_name,
            outcome=execution.outcome,
            skip_reason=execution.skip_reason,
            attempts=execution.attempts,
            started_at=execution.started_at,
            listings_discovered=len(execution.listings),
            errors=execution.errors,
            error_type=execution.error_type,
            error=execution.error,
        )

        if execution.listings:
            try:
                self._process(source, execution.listings, metrics, child.id, query.keywords)
            except Exception as exc:
                # Persistence failed mid-source (a bug or a DB error). Undo this source's
                # partial work; earlier sources were already committed.
                if self.dry_run:
                    raise
                self.s.rollback()
                metrics = SourceRunMetrics(
                    source=key,
                    display_name=manifest.display_name,
                    outcome=SourceOutcome.FAILED,
                    attempts=execution.attempts,
                    started_at=execution.started_at,
                    listings_discovered=len(execution.listings),
                    errors=execution.errors + 1,
                    error_type=type(exc).__name__,
                    error=REDACTOR.redact_text(f"processing failed: {exc}"),
                )

        metrics.finished_at = self.clock.now()
        metrics.duration_seconds = round(time.perf_counter() - t0, 3)
        if metrics.failed:
            self.recorder.failure(
                child.id,
                "source.failed",
                error_type=metrics.error_type or "Unknown",
                message=metrics.error or "",
                attempt=metrics.attempts or None,
                component=component,
            )
        sink(
            "source.completed",
            source=key,
            status=metrics.outcome.value,
            duration_seconds=metrics.duration_seconds,
            attempts=metrics.attempts,
            discovered=metrics.listings_discovered,
            normalized=metrics.normalized,
            out_of_scope=metrics.out_of_scope,
            rejected=metrics.rejected,
            duplicates=metrics.duplicates,
            new=metrics.new_jobs,
            persisted=metrics.persisted,
        )
        self.recorder.finish(
            child.id, RunStatus.FAILED if metrics.failed else RunStatus.SUCCEEDED, metrics
        )
        self._checkpoint()
        return metrics

    def _process(
        self,
        source: JobSource,
        listings: list[RawListing],
        m: SourceRunMetrics,
        child_id: str,
        keywords: tuple[str, ...],
    ) -> None:
        key = source.manifest.key
        now = self.clock.now()
        dedupe_cfg = self.settings.dedupe
        seen: dict[str, str] = {}
        created: set[str] = set()
        changed: set[str] = set()
        component = f"source:{key}"

        def reject(stage: str, raw: RawListing, cid: str, **data: Any) -> None:
            m.rejected += 1
            self._event(
                "job.rejected",
                level=EventLevel.WARNING,
                run_id=child_id,
                component=component,
                correlation_id=cid,
                stage=stage,
                source=key,
                source_job_id=raw.source_job_id,
                **data,
            )

        for raw in listings:
            with correlation_context() as cid:
                try:
                    draft = source.normalize(raw)
                except Exception as exc:
                    reject("normalize", raw, cid, error_type=type(exc).__name__, message=str(exc))
                    continue
                if draft.source != key or draft.source_job_id != raw.source_job_id:
                    reject("normalize", raw, cid, message="draft identity does not match listing")
                    continue
                m.normalized += 1
                if not title_in_scope(draft.title, keywords):
                    m.out_of_scope += 1  # e.g. the rest of a full ATS board; counted, not stored
                    continue
                draft = enrich(
                    draft,
                    skill_vocabulary=self.scoring_cfg.skill_vocabulary,
                    skill_aliases=self.scoring_cfg.skill_aliases,
                )
                issues = validate_draft(draft, now)
                if not is_valid(issues):
                    reject(
                        "validate",
                        raw,
                        cid,
                        issues=[i.message for i in issues if i.severity == Severity.ERROR],
                    )
                    continue
                m.valid_listings += 1

                fp = fingerprint(draft)
                decision = decide(fp, self.jobs.dedupe_candidates(fp), dedupe_cfg)
                result = self.jobs.ingest(draft, decision, self.run_id)
                job_id = result.job.id
                if decision.kind == DedupeKind.SAME_LISTING:
                    if job_id in self.created or job_id in created:
                        m.duplicates += 1  # the same listing twice within this run
                    else:
                        m.previously_seen += 1
                    if result.content_changed:
                        m.updated_jobs += 1
                        m.persisted += 1
                        changed.add(job_id)
                elif decision.kind == DedupeKind.DUPLICATE:
                    m.duplicates += 1
                    m.persisted += 1
                    created.add(job_id)
                    self._event(
                        "job.duplicate",
                        level=EventLevel.DEBUG,
                        run_id=child_id,
                        component=component,
                        correlation_id=cid,
                        job_id=job_id,
                        rule=decision.rule,
                        group=decision.group_id,
                    )
                else:
                    m.new_jobs += 1
                    m.persisted += 1
                    created.add(job_id)
                    if decision.kind == DedupeKind.POSSIBLE_DUPLICATE:
                        m.possible_duplicates += 1
                seen.setdefault(job_id, key)

        # Only now that the whole source succeeded does its work join the run's state.
        for job_id, src in seen.items():
            self.seen.setdefault(job_id, src)
        self.created |= created
        self.changed |= changed

    # ---------------------------------------------------------- score & select

    def _score_and_select(self, metrics: PipelineMetrics) -> list[SelectedJob]:
        profile = self.loaded.profile if self.loaded else None
        now = self.clock.now()
        engine = ScoringEngine(self.scoring_cfg)
        facts = (
            CandidateFacts.from_profile(
                profile,
                now.date(),
                self.scoring_cfg.skill_aliases,
                self.scoring_cfg.skill_vocabulary,
            )
            if profile
            else CandidateFacts()
        )
        criteria = SearchCriteria.build(self.search, profile.preferences if profile else None)
        companies = {c.normalized_name: c for c in self.m.config.sources.companies}
        threshold = self.scoring_cfg.high_fit_threshold
        config_hash = self.scoring_cfg.config_hash

        candidates: list[Candidate] = []
        score_rows: dict[str, Any] = {}
        jobs = [self.jobs.get(job_id) for job_id in self.seen]
        canonical = [j for j in jobs if j.is_canonical]
        metrics.jobs_evaluated = len(canonical)
        for job in canonical:
            row = self.jobs.find_score(
                job.id, self.search_profile_id, self.profile_version_id, config_hash
            )
            if row is None or job.id in self.changed:
                result = engine.score(
                    scoring_job(job, companies.get(job.company_key)), facts, criteria, now
                )
                row = self.jobs.record_score(
                    job.id, result, self.search_profile_id, self.profile_version_id
                )
                metrics.jobs_scored += 1
            elif job.status == JobStatus.DISCOVERED:  # reappeared after expiring
                self.jobs.transition(job.id, JobStatus.SCREENED, Actor.SYSTEM)
            score_rows[job.id] = row
            if row.blocked:
                metrics.blocked_jobs += 1
            elif row.score >= threshold:
                metrics.high_fit_jobs += 1
            candidates.append(
                Candidate(
                    job_id=job.id,
                    score=row.score,
                    blocked=row.blocked,
                    is_canonical=job.is_canonical,
                    screened=job.status == JobStatus.SCREENED,
                    posted_at=job.posted_at,
                    discovered_at=job.discovered_at,
                )
            )

        policy = self.search.selection
        available = slots(
            policy.max_application_packages, self.jobs.pending_selections(self.search_profile_id)
        )
        chosen = rank(candidates, policy.min_score)[:available]
        selected: list[SelectedJob] = []
        by_source = {s.source: s for s in metrics.per_source}
        for position, cand in enumerate(chosen, start=1):
            row = score_rows[cand.job_id]
            self.jobs.select(cand.job_id, self.search_profile_id, self.run_id, row, position)
            job = self.jobs.get(cand.job_id)
            src = self.seen[cand.job_id]
            if src in by_source:
                by_source[src].selected += 1
            selected.append(
                SelectedJob(
                    job_id=job.id,
                    rank=position,
                    score=row.score,
                    title=job.title,
                    company=job.company,
                    source=job.source,
                    url=job.application_url or job.job_url,
                )
            )
            self._event(
                "job.selected", job_id=job.id, rank=position, score=row.score, source=job.source
            )
        metrics.selected = len(selected)
        self._event(
            "selection.completed",
            evaluated=metrics.jobs_evaluated,
            scored=metrics.jobs_scored,
            high_fit=metrics.high_fit_jobs,
            blocked=metrics.blocked_jobs,
            slots=available,
            selected=metrics.selected,
        )
        self._checkpoint()
        return selected

    # ----------------------------------------------------------------- helpers

    def _target_companies(self) -> tuple[CompanyEntry, ...]:
        sources = self.m.config.sources
        if self.search.watchlist:
            return tuple(sources.watchlist(self.search.watchlist))
        return sources.companies

    @staticmethod
    def _status(per_source: list[SourceRunMetrics]) -> RunStatus:
        """SUCCEEDED if nothing failed (skips are not failures), FAILED if every source
        that ran failed, PARTIAL otherwise."""
        executed = [s for s in per_source if s.executed]
        failed = [s for s in executed if s.failed]
        if not failed:
            return RunStatus.SUCCEEDED
        return RunStatus.FAILED if len(failed) == len(executed) else RunStatus.PARTIAL

    def _checkpoint(self) -> None:
        if self.dry_run:
            self.s.flush()
        else:
            self.s.commit()

    def _event(
        self,
        event: str,
        *,
        level: EventLevel = EventLevel.INFO,
        run_id: str | None = None,
        component: str | None = None,
        correlation_id: str | None = None,
        job_id: str | None = None,
        **data: Any,
    ) -> None:
        """Write the event to the run trace (DB) and the structured log."""
        self.recorder.event(
            run_id or self.run_id,
            event,
            level=level,
            component=component,
            correlation_id=correlation_id,
            job_id=job_id,
            **data,
        )
        log_method = getattr(self.m.log, level.value.lower())
        log_method(event, component=component or "manager", job_id=job_id, **data)

    def _record_run_failure(self, error: str, metrics: PipelineMetrics) -> None:
        if self.dry_run:
            return
        try:
            self.s.rollback()
            if self.recorder.exists(self.run_id):
                self.recorder.failure(
                    self.run_id, "run.failed", error_type="RunError", message=error
                )
                self.recorder.finish(self.run_id, RunStatus.FAILED, metrics)
                self.s.commit()
        except Exception:
            self.s.rollback()
            self.m.log.exception("run.failure_not_recorded")

    def _result(
        self,
        status: RunStatus,
        started_at: datetime,
        duration: float,
        metrics: PipelineMetrics,
        selected: list[SelectedJob],
        error: str | None = None,
    ) -> RunResult:
        return RunResult(
            run_id=self.run_id,
            search_profile=self.search.name,
            status=status,
            dry_run=self.dry_run,
            started_at=started_at,
            finished_at=self.clock.now(),
            duration_seconds=duration,
            metrics=metrics,
            selected=selected,
            warnings=self.warnings,
            error=error,
        )
