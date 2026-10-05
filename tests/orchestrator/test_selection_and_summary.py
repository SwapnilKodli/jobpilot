from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobpilot.domain.enums import RunStatus, SourceOutcome
from jobpilot.observability.metrics import PipelineMetrics, SourceRunMetrics
from jobpilot.orchestrator.manager import RunResult, SelectedJob
from jobpilot.orchestrator.selection import Candidate, rank, slots
from jobpilot.orchestrator.summary import can_encode, format_duration, render_run

T = datetime(2026, 10, 5, tzinfo=UTC)


def cand(job_id: str, score: float, **kw: object) -> Candidate:
    data: dict[str, object] = {
        "job_id": job_id,
        "score": score,
        "blocked": False,
        "is_canonical": True,
        "screened": True,
        "posted_at": T,
        "discovered_at": T,
    }
    data.update(kw)
    return Candidate(**data)  # type: ignore[arg-type]


def test_rank_filters_and_orders_deterministically() -> None:
    pool = [
        cand("a", 80),
        cand("b", 90),
        cand("c", 90, posted_at=T + timedelta(days=1)),  # newer wins the tie
        cand("d", 95, blocked=True),
        cand("e", 99, is_canonical=False),
        cand("f", 99, screened=False),
        cand("g", 40),
    ]
    assert [c.job_id for c in rank(pool, min_score=50)] == ["c", "b", "a"]
    assert [c.job_id for c in rank(list(reversed(pool)), min_score=50)] == ["c", "b", "a"]


def test_slots_cap_pending_queue() -> None:
    assert slots(5, 0) == 5
    assert slots(5, 3) == 2
    assert slots(5, 9) == 0


def test_format_duration() -> None:
    assert format_duration(4.24) == "4.2s"
    assert format_duration(134) == "2m 14s"
    assert format_duration(3725) == "1h 02m"


def _result(**kw: object) -> RunResult:
    per_source = [
        SourceRunMetrics(
            source="greenhouse", display_name="Greenhouse", listings_discovered=42, attempts=1
        ),
        SourceRunMetrics(source="lever", display_name="Lever", listings_discovered=31, attempts=2),
        SourceRunMetrics(
            source="ashby", display_name="Ashby", outcome=SourceOutcome.FAILED, attempts=3,
            error_type="TransientSourceError", error="HTTP 503",
        ),
        SourceRunMetrics(source="adzuna", display_name="Adzuna", outcome=SourceOutcome.SKIPPED,
                         skip_reason="not configured"),
    ]  # fmt: skip
    metrics = PipelineMetrics.from_sources(per_source)
    metrics.selected = 1
    data: dict[str, object] = {
        "run_id": "01TESTRUN",
        "search_profile": "swe-2027",
        "status": RunStatus.PARTIAL,
        "dry_run": False,
        "started_at": T,
        "finished_at": T,
        "duration_seconds": 134,
        "metrics": metrics,
        "selected": [
            SelectedJob(
                job_id="j",
                rank=1,
                score=88,
                title="Product Engineer",
                company="Acme",
                source="greenhouse",
            )
        ],
    }
    data.update(kw)
    return RunResult.model_validate(data)


def test_render_contains_every_section() -> None:
    text = render_run(_result())
    for expected in (
        "JobPilot Run", "Sources:", "Greenhouse", "42 discovered", "(1 retry)",
        "FAILED after 3 attempts - TransientSourceError: HTTP 503", "skipped: not configured",
        "Pipeline:", "Discovered", "Previously Seen", "High Fit", "Selected",
        "1. [ 88] Product Engineer", "Run status: PARTIAL", "Duration:   2m 14s",
    ):  # fmt: skip
        assert expected in text, expected


def test_render_ascii_fallback_and_dry_run_banner() -> None:
    text = render_run(_result(dry_run=True), unicode=False)
    assert "[DRY RUN - nothing saved]" in text
    assert can_encode(text, "ascii")
    assert not can_encode(render_run(_result()), "ascii")
    assert can_encode(render_run(_result()), "utf-8")
