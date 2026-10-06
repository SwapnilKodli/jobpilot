"""End-to-end orchestrator behaviour against scripted fake sources and a real SQLite DB."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from jobpilot.domain.enums import Actor, EmploymentType, JobStatus, RunStatus, SourceOutcome
from jobpilot.domain.errors import (
    ConfigError,
    HumanActionRequired,
    SourceError,
    TransientSourceError,
)
from jobpilot.security.redaction import REDACTED
from jobpilot.services.jobs import JobService
from jobpilot.sources.base import HealthState
from tests.orchestrator.conftest import Env, m
from tests.orchestrator.fakes import ScriptedSource, listing

GOOD = [
    listing(1, "Software Engineer", description="Python and SQL. 0-1 years of experience."),
    listing(2, "Software Engineer Intern", company="Beta", description="Python, React"),
    listing(3, "Backend Software Developer", company="Gamma", location="Pune, India"),
]


def source_metrics(result: Any, key: str) -> Any:
    return next(s for s in result.metrics.per_source if s.source == key)


# --------------------------------------------------------------------------- happy path


def test_successful_run_end_to_end(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    result = env.run()

    assert result.status == RunStatus.SUCCEEDED
    mtr = result.metrics
    assert (mtr.sources_queried, mtr.listings_discovered, mtr.valid_listings) == (1, 3, 3)
    assert (mtr.new_jobs, mtr.previously_seen, mtr.duplicates_removed) == (3, 0, 0)
    assert mtr.jobs_scored == mtr.jobs_evaluated == 3
    assert mtr.selected == len(result.selected) > 0
    assert mtr.consistency_issues() == []
    src = source_metrics(result, "alpha")
    assert (src.outcome, src.attempts, src.normalized, src.persisted) == (
        SourceOutcome.SUCCEEDED,
        1,
        3,
        3,
    )
    assert src.selected == mtr.selected

    # persisted state
    assert env.count(m.Job) == 3
    assert env.count(m.JobScore) == 3
    assert env.count(m.JobSelection) == mtr.selected
    run = env.query(lambda s: s.get(m.AgentRun, result.run_id))
    assert run.status == RunStatus.SUCCEEDED and run.finished_at is not None
    assert run.metrics["new_jobs"] == 3
    children = env.count(m.AgentRun, m.AgentRun.parent_run_id == result.run_id)
    assert children == 1


def test_enrichment_and_scoring_reach_the_database(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD[:1]))
    env.run()
    job = env.query(lambda s: s.scalars(select(m.Job)).one())
    assert job.skills == ["python", "sql"]
    assert job.experience_min_years == 0
    assert "skills" in job.source_metadata["enriched"]
    score = env.query(lambda s: s.scalars(select(m.JobScore)).one())
    assert score.profile_version_id is not None
    reasons = {r["factor"]: r for r in score.reasons}
    assert reasons["skill_match"]["data"]["matched"] == ["python", "sql"]
    assert reasons["skill_match"]["data"]["extracted"] is True
    assert reasons["location"]["data"]["match"] == "bengaluru"


def test_runs_without_a_profile_with_a_warning(env: Env) -> None:
    env.with_profile = False
    env.add(ScriptedSource("alpha", GOOD))
    result = env.run()
    assert result.status == RunStatus.SUCCEEDED
    assert any("no candidate profile" in w for w in result.warnings)
    assert env.query(lambda s: s.scalars(select(m.JobScore.profile_version_id)).first()) is None


def test_query_comes_from_search_profile(env: Env) -> None:
    src = env.add(ScriptedSource("alpha", []))
    env.search = {"locations": ["Bengaluru"], "posted_within_days": 14}
    env.run()
    q = src.queries[0]
    assert "software engineer" in q.keywords
    assert q.locations == ("Bengaluru",)
    assert q.posted_within_days == 14


# --------------------------------------------------------------------- empty & failures


def test_empty_source(env: Env) -> None:
    env.add(ScriptedSource("alpha", []))
    result = env.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.metrics.listings_discovered == 0
    assert result.selected == []


def test_no_sources_enabled(env: Env) -> None:
    result = env.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.metrics.sources_queried == 0


def test_non_retryable_failure_is_not_retried(env: Env) -> None:
    src = env.add(ScriptedSource("alpha", GOOD, failures=[SourceError("bad response shape")]))
    result = env.run()
    assert result.status == RunStatus.FAILED
    s = source_metrics(result, "alpha")
    assert (s.outcome, s.attempts, s.error_type) == (SourceOutcome.FAILED, 1, "SourceError")
    assert src.attempts == 1
    assert env.sleeps == []


def test_unexpected_exception_is_isolated(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD, failures=[ZeroDivisionError("bug")]))
    env.add(ScriptedSource("beta", [listing(9, company="Delta")]))
    result = env.run()
    assert result.status == RunStatus.PARTIAL
    assert source_metrics(result, "beta").new_jobs == 1


def test_retry_with_backoff_then_success(env: Env) -> None:
    src = env.add(
        ScriptedSource(
            "alpha", GOOD, failures=[TransientSourceError("429"), TransientSourceError("503")]
        )
    )
    result = env.run()
    s = source_metrics(result, "alpha")
    assert (s.outcome, s.attempts, s.listings_discovered) == (SourceOutcome.SUCCEEDED, 3, 3)
    assert src.attempts == 3
    assert env.sleeps == [2, 4]  # exponential backoff from settings
    assert result.status == RunStatus.SUCCEEDED


def test_retries_exhausted_then_other_sources_continue(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD, failures=[TransientSourceError("503")] * 5))
    env.add(ScriptedSource("beta", [listing(9, company="Delta")]))
    result = env.run()
    alpha, beta = source_metrics(result, "alpha"), source_metrics(result, "beta")
    assert (alpha.outcome, alpha.attempts) == (SourceOutcome.FAILED, 3)
    assert beta.outcome == SourceOutcome.SUCCEEDED
    assert result.status == RunStatus.PARTIAL
    assert env.count(m.Job) == 1
    assert result.metrics.sources_failed == 1


def test_per_source_attempt_override(env: Env) -> None:
    src = env.add(
        ScriptedSource("alpha", GOOD, failures=[TransientSourceError("503")] * 5), max_attempts=1
    )
    result = env.run()
    assert source_metrics(result, "alpha").attempts == 1
    assert src.attempts == 1


def test_timeout(env: Env) -> None:
    env.add(ScriptedSource("slow", GOOD, delay_seconds=2.0), timeout_seconds=0.2)
    env.add(ScriptedSource("beta", [listing(9, company="Delta")]))
    result = env.run()
    slow = source_metrics(result, "slow")
    assert slow.outcome == SourceOutcome.TIMED_OUT
    assert slow.attempts == 1  # retry_on_timeout is off by default
    assert slow.duration_seconds < 1.5
    assert result.status == RunStatus.PARTIAL


def test_human_action_required_stops_without_retry(env: Env) -> None:
    src = env.add(ScriptedSource("alpha", GOOD, failures=[HumanActionRequired("CAPTCHA shown")]))
    result = env.run()
    s = source_metrics(result, "alpha")
    assert (s.outcome, s.attempts) == (SourceOutcome.NEEDS_HUMAN, 1)
    assert src.attempts == 1


def test_unhealthy_and_unconfigured_sources(env: Env) -> None:
    env.add(ScriptedSource("down", GOOD, health=HealthState.UNAVAILABLE))
    env.add(ScriptedSource("keyed", GOOD, secret="keyed/api_key"))
    env.add(ScriptedSource("beta", [listing(9, company="Delta")]))
    result = env.run()
    assert source_metrics(result, "down").outcome == SourceOutcome.FAILED
    keyed = source_metrics(result, "keyed")
    assert keyed.outcome == SourceOutcome.SKIPPED
    assert "not configured" in (keyed.skip_reason or "")
    assert result.status == RunStatus.PARTIAL  # only 'down' failed; skipped is not a failure


def test_explicitly_listed_but_unavailable_sources_are_reported(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    env.source_settings["off"] = {"enabled": False}
    env.source_settings["planned"] = {"enabled": True}  # enabled but no connector registered
    env.search = {"sources": ["alpha", "off", "planned", "ghost"]}
    result = env.run()
    reasons = {s.source: s.skip_reason for s in result.metrics.per_source}
    assert reasons == {
        "alpha": None,
        "off": "disabled in sources.yaml",
        "planned": "no connector implemented yet",
        "ghost": "not listed in sources.yaml",
    }
    assert result.status == RunStatus.SUCCEEDED
    assert result.metrics.sources_skipped == 3


def test_normalization_failure_rejects_only_that_listing(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD, break_normalize={"2"}))
    result = env.run()
    s = source_metrics(result, "alpha")
    assert (s.listings_discovered, s.normalized, s.rejected, s.new_jobs) == (3, 2, 1, 2)
    events = env.query(
        lambda sess: sess.scalars(
            select(m.AgentEvent).where(m.AgentEvent.event == "job.rejected")
        ).all()
    )
    assert len(events) == 1
    assert events[0].data["stage"] == "normalize"
    assert events[0].data["source_job_id"] == "2"
    assert events[0].correlation_id


def test_validation_failure_rejects(env: Env) -> None:
    future = (env.clock.now() + timedelta(days=10)).isoformat()
    env.add(ScriptedSource("alpha", [*GOOD, listing(4, posted_at=future)]))
    result = env.run()
    s = source_metrics(result, "alpha")
    assert (s.rejected, s.valid_listings) == (1, 3)


def test_processing_failure_rolls_back_only_that_source(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    env.add(ScriptedSource("beta", [listing(9, company="Delta")]))
    original = JobService.ingest

    def flaky(self: JobService, draft: Any, decision: Any, run_id: Any) -> Any:
        if draft.source == "alpha" and draft.source_job_id == "3":
            raise RuntimeError("disk full")
        return original(self, draft, decision, run_id)

    monkeypatch.setattr(JobService, "ingest", flaky)
    result = env.run()
    alpha = source_metrics(result, "alpha")
    assert alpha.outcome == SourceOutcome.FAILED
    assert "disk full" in (alpha.error or "")
    # alpha's first two jobs were rolled back with it; beta's job is kept.
    assert env.query(lambda s: sorted(s.scalars(select(m.Job.source)).all())) == ["beta"]
    assert result.status == RunStatus.PARTIAL


# ------------------------------------------------------------- duplicates & idempotency


def test_cross_source_duplicates(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    env.add(
        ScriptedSource(
            "beta",
            [
                listing("b1", "Software Engineer", location="Bangalore"),
                listing("b2", "Data Analyst", company="Zeta"),
            ],
        )
    )
    result = env.run()
    assert result.metrics.duplicates_removed == 1
    # "Data Analyst" matches none of the search's role keywords: counted, never stored
    assert result.metrics.out_of_scope_listings == 1
    assert result.metrics.new_jobs == 3
    assert env.count(m.Job) == 4
    assert env.count(m.Job, m.Job.is_canonical.is_(False)) == 1
    # only canonical jobs are evaluated, scored and selectable
    assert result.metrics.jobs_evaluated == 3
    assert result.metrics.consistency_issues() == []


def test_same_listing_twice_in_one_discovery(env: Env) -> None:
    env.add(ScriptedSource("alpha", [GOOD[0], GOOD[0]]))
    result = env.run()
    assert (result.metrics.new_jobs, result.metrics.duplicates_removed) == (1, 1)
    assert env.count(m.Job) == 1


def test_repeated_runs_are_idempotent(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    env.add(ScriptedSource("beta", [listing("b1", "Software Engineer", location="Bangalore")]))
    first = env.run()
    counts = {t: env.count(t) for t in (m.Job, m.JobScore, m.JobSelection, m.Company)}
    env.clock.advance(timedelta(hours=6))
    second = env.run()

    assert second.status == RunStatus.SUCCEEDED
    assert {t: env.count(t) for t in counts} == counts  # no new jobs, scores, selections
    s = second.metrics
    assert (s.new_jobs, s.duplicates_removed, s.updated_jobs) == (0, 0, 0)
    assert s.previously_seen == first.metrics.new_jobs + first.metrics.duplicates_removed
    assert s.jobs_scored == 0
    assert s.jobs_evaluated == first.metrics.jobs_evaluated
    assert s.selected == 0  # the pending queue is unchanged, so nothing new is shortlisted
    last_seen = env.query(lambda sess: set(sess.scalars(select(m.Job.last_seen_at)).all()))
    assert last_seen == {env.clock.now()}  # timestamps advanced
    discovered = env.query(lambda sess: set(sess.scalars(select(m.Job.discovered_at)).all()))
    assert discovered == {env.clock.now() - timedelta(hours=6)}  # first-seen time kept
    assert env.count(m.AgentRun, m.AgentRun.parent_run_id.is_(None)) == 2


def test_changed_listing_is_updated_and_rescored(env: Env) -> None:
    src = env.add(ScriptedSource("alpha", GOOD))
    env.run()
    src.listings = [{**GOOD[0], "description": "Now asks for 5+ years of experience."}, *GOOD[1:]]
    second = env.run()
    assert (second.metrics.updated_jobs, second.metrics.jobs_scored) == (1, 1)
    assert env.count(m.JobScore) == 3  # updated in place, not duplicated
    job = env.query(lambda s: s.scalars(select(m.Job).where(m.Job.source_job_id == "1")).one())
    assert job.description.startswith("Now asks")


# ------------------------------------------------------------------- scoring & selection


def _many(n: int) -> list[dict[str, Any]]:
    return [
        listing(
            i,
            "Software Engineer",
            company=f"Co{i}",
            description="Python SQL" if i % 2 else "Python",
        )
        for i in range(1, n + 1)
    ]


def test_selection_limit_and_ranking(env: Env) -> None:
    env.add(ScriptedSource("alpha", _many(7)))
    env.search = {"selection": {"min_score": 0, "max_application_packages": 3}}
    result = env.run()
    assert result.metrics.selected == 3
    assert [s.rank for s in result.selected] == [1, 2, 3]
    scores = [s.score for s in result.selected]
    assert scores == sorted(scores, reverse=True)
    all_scores = env.query(
        lambda s: sorted(s.scalars(select(m.JobScore.score)).all(), reverse=True)
    )
    assert scores == all_scores[:3]
    assert env.count(m.Job, m.Job.status == JobStatus.SHORTLISTED) == 3


def test_selection_tops_up_when_queue_drains(env: Env) -> None:
    env.add(ScriptedSource("alpha", _many(7)))
    env.search = {"selection": {"min_score": 0, "max_application_packages": 3}}
    first = env.run()
    assert env.run().metrics.selected == 0
    # You dismiss one shortlisted job in the dashboard -> one slot frees up.
    with env.factory()() as s:
        JobService(s, env.clock).transition(
            first.selected[0].job_id, JobStatus.DISMISSED, Actor.USER
        )
        s.commit()
    third = env.run()
    assert third.metrics.selected == 1
    assert third.selected[0].job_id not in {j.job_id for j in first.selected}


def test_blocked_and_low_scores_are_not_selected(env: Env) -> None:
    env.add(
        ScriptedSource(
            "alpha",
            [
                listing(1, "Senior Software Engineer"),  # seniority blocker
                listing(
                    2, "Software Engineer", employment_type=EmploymentType.CONTRACT
                ),  # type blocker
                listing(3, "Software Engineer", description="Requires 4+ years of experience."),
                listing(4, "Software Engineer Intern", company="Beta"),
            ],
        )
    )
    result = env.run()
    assert result.metrics.blocked_jobs == 3
    assert [s.title for s in result.selected] == ["Software Engineer Intern"]


def test_min_score_threshold(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    env.search = {"selection": {"min_score": 100, "max_application_packages": 5}}
    assert env.run().metrics.selected == 0


# ------------------------------------------------------------------------------ dry run


def test_dry_run_persists_nothing(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    env.factory()  # schema exists, empty
    result = env.run(dry_run=True)
    assert result.dry_run is True
    assert result.metrics.new_jobs == 3 and result.metrics.selected > 0
    for model in (m.Job, m.JobScore, m.JobSelection, m.AgentRun, m.AgentEvent, m.SearchProfile,
                  m.CandidateProfileSnapshot, m.Company):  # fmt: skip
        assert env.count(model) == 0, model.__tablename__
    # ...and a real run afterwards behaves exactly like a first run.
    real = env.run()
    assert real.metrics.new_jobs == 3
    assert real.metrics.selected == result.metrics.selected


def test_dry_run_after_real_run_reports_but_does_not_change(env: Env) -> None:
    src = env.add(ScriptedSource("alpha", GOOD))
    env.run()
    before = {t: env.count(t) for t in (m.Job, m.JobScore, m.AgentRun, m.AgentEvent)}
    src.listings = [*GOOD, listing(7, company="Eta")]
    dry = env.run(dry_run=True)
    assert (dry.metrics.new_jobs, dry.metrics.previously_seen) == (1, 3)
    assert {t: env.count(t) for t in before} == before


# --------------------------------------------------------------------- audit & secrets


def test_run_and_event_trail(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD, failures=[TransientSourceError("503")]))
    result = env.run()
    events = env.query(
        lambda s: [
            (e.event, e.run_id == result.run_id)
            for e in s.scalars(select(m.AgentEvent).order_by(m.AgentEvent.at, m.AgentEvent.seq))
        ]
    )
    names = [e for e, _ in events]
    for expected in ("run.started", "source.started", "source.attempt.failed", "source.retry.wait",
                     "source.completed", "selection.completed", "run.completed"):  # fmt: skip
        assert expected in names, expected
    child_events = {e for e, on_parent in events if not on_parent}
    assert {"source.started", "source.completed"} <= child_events
    completed = env.query(
        lambda s: s.scalars(
            select(m.AgentEvent).where(m.AgentEvent.event == "source.completed")
        ).one()
    )
    assert completed.data["status"] == "SUCCEEDED"
    assert completed.data["attempts"] == 2
    assert "duration_seconds" in completed.data


def test_secrets_never_reach_events_or_logs(env: Env, tmp_path: Any) -> None:
    from jobpilot.observability.logging import configure_logging

    secret = "sk-test-SUPERSECRET-123456"
    log_file = tmp_path / "log.jsonl"
    configure_logging(level="DEBUG", log_file=log_file, console=False)

    class LeakySource(ScriptedSource):
        def discover(self, query: Any, ctx: Any) -> Any:
            key = ctx.credentials.get("leaky/api_key")
            raise SourceError(f"auth failed for key={key} Authorization: Bearer {key}")

    env.environ = {"JOBPILOT_SECRET__LEAKY__API_KEY": secret}
    env.add(LeakySource("leaky", GOOD, secret="leaky/api_key"))
    result = env.run()
    assert source_metrics(result, "leaky").outcome == SourceOutcome.FAILED

    stored = env.query(
        lambda s: (
            json.dumps([e.data for e in s.scalars(select(m.AgentEvent))])
            + json.dumps([r.metrics for r in s.scalars(select(m.AgentRun))])
        )
    )
    assert secret not in stored
    assert REDACTED in stored
    assert secret not in log_file.read_text(encoding="utf-8")
    assert secret not in result.model_dump_json()  # the CLI prints this


def test_unknown_search_profile(env: Env) -> None:
    with pytest.raises(ConfigError, match="unknown search profile"):
        env.manager().run("nope")


def test_invalid_profile_is_a_config_error(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD))
    mgr = env.manager()
    (env.root / "data" / "profile" / "profile.yaml").write_text(
        "hobbies: [chess]\n", encoding="utf-8"
    )
    with pytest.raises(Exception, match="hobbies"):
        mgr.run("swe")
    assert env.count(m.AgentRun) == 0


def test_reference_fake_source_through_the_manager(env: Env) -> None:
    """The Phase 3 contract source, with its declared secret and HTTP client."""
    from tests.sources.fakes import SAMPLE_PAYLOAD, FakeBoardSource, FakeHttp

    env.http = FakeHttp(SAMPLE_PAYLOAD)
    env.environ = {"JOBPILOT_SECRET__FAKEBOARD__API_KEY": "fake-key-abcdef"}
    env.add(FakeBoardSource())
    result = env.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.metrics.new_jobs == 1  # "Product Engineer" is outside this SWE search
    assert result.metrics.out_of_scope_listings == 1
    url, params = env.http.calls[0]
    assert url.endswith("/jobs")
    assert params["key"] == "fake-key-abcdef"  # the source received only its own secret

    # Without the secret the source is skipped, not failed.
    env.environ = {}
    assert source_metrics(env.run(), "fakeboard").outcome == SourceOutcome.SKIPPED


def test_without_http_client_sources_fail_clearly(env: Env) -> None:
    """Until Phase 5 the default HTTP client refuses requests with a clear message."""
    from tests.sources.fakes import FakeBoardSource

    env.environ = {"JOBPILOT_SECRET__FAKEBOARD__API_KEY": "fake-key-abcdef"}
    env.add(FakeBoardSource())
    s = source_metrics(env.run(), "fakeboard")
    assert s.outcome == SourceOutcome.FAILED
    assert "no HTTP client" in (s.error or "")


def test_server_retry_after_is_honoured(env: Env) -> None:
    """A 429 with Retry-After: 30 waits 30s, not the configured 2s backoff."""
    env.add(ScriptedSource("alpha", GOOD, failures=[TransientSourceError("429", retry_after=30)]))
    result = env.run()
    assert source_metrics(result, "alpha").outcome == SourceOutcome.SUCCEEDED
    assert env.sleeps == [30]


def test_real_connectors_end_to_end(env: Env) -> None:
    """Greenhouse + Lever + Ashby through the whole pipeline (fixtures, no network)."""
    from jobpilot.sources.ats.ashby import AshbySource
    from jobpilot.sources.ats.greenhouse import GreenhouseSource
    from jobpilot.sources.ats.lever import LeverSource
    from tests.sources.ats_fixtures import ASHBY_BOARD, GREENHOUSE_BOARD, LEVER_BOARD, RouterHttp

    env.http = RouterHttp(
        {
            "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs": GREENHOUSE_BOARD,
            "https://api.lever.co/v0/postings/exampleco": LEVER_BOARD,
            "https://api.ashbyhq.com/posting-api/job-board/exampleco": ASHBY_BOARD,
        }
    )
    env.companies = [
        {
            "name": "Example Co",
            "tags": ["startup"],
            "boards": [
                {"ats": "greenhouse", "board": "exampleco"},
                {"ats": "lever", "board": "exampleco"},
                {"ats": "ashby", "board": "exampleco"},
            ],
        }
    ]
    env.search = {
        "roles": ["software_engineer"],
        "keywords": {"include": ["software engineer", "forward deployed", "product engineer"]},
    }
    for source in (GreenhouseSource(), LeverSource(), AshbySource()):
        env.add(source)
    result = env.run()
    assert result.status == RunStatus.SUCCEEDED
    by = {s.source: s for s in result.metrics.per_source}
    assert (by["greenhouse"].listings_discovered, by["greenhouse"].out_of_scope) == (2, 1)  # AE
    assert (by["lever"].listings_discovered, by["lever"].new_jobs) == (2, 2)
    assert (by["ashby"].listings_discovered, by["ashby"].out_of_scope) == (2, 1)  # ML intern
    assert result.metrics.new_jobs == 4
    assert result.metrics.consistency_issues() == []
    fde = env.query(
        lambda s: s.scalars(select(m.Job).where(m.Job.title == "Forward Deployed Engineer")).one()
    )
    assert {"python", "sql"} <= set(fde.skills)  # extracted from the HTML description
    assert fde.experience_max_years == 1
    assert env.run().metrics.previously_seen == 4  # idempotent against real connectors


def test_result_cap_is_never_silent(env: Env) -> None:
    env.add(ScriptedSource("alpha", GOOD), max_results=2)
    result = env.run()
    assert source_metrics(result, "alpha").listings_discovered == 2
    capped = env.query(
        lambda s: s.scalars(
            select(m.AgentEvent).where(m.AgentEvent.event == "source.result_cap_reached")
        ).all()
    )
    assert len(capped) == 1
    assert capped[0].level.value == "WARNING"
