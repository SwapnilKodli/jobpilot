"""Greenhouse, Lever and Ashby connectors against synthetic fixtures (no network)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from jobpilot.config.models import CompanyEntry, SourceSettings
from jobpilot.config.settings import HttpSettings
from jobpilot.domain.clock import FixedClock
from jobpilot.domain.enums import EmploymentType, RemoteStatus, SalaryPeriod
from jobpilot.domain.errors import SourceError, TransientSourceError
from jobpilot.security.secrets import EnvSecretProvider
from jobpilot.sources.ats.ashby import AshbySource
from jobpilot.sources.ats.common import clean_requisition, employment_from_text
from jobpilot.sources.ats.greenhouse import GreenhouseSource
from jobpilot.sources.ats.lever import LeverSource
from jobpilot.sources.base import DiscoveryQuery
from jobpilot.sources.catalog import default_registry
from jobpilot.sources.http import polite_http_factory
from jobpilot.sources.registry import build_context
from tests.sources.ats_fixtures import ASHBY_BOARD, GREENHOUSE_BOARD, LEVER_BOARD, RouterHttp
from tests.sources.contract import assert_source_contract

GH = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
LV = "https://api.lever.co/v0/postings/{}"
AB = "https://api.ashbyhq.com/posting-api/job-board/{}"

COMPANIES = (
    CompanyEntry.model_validate(
        {
            "name": "Example Co",
            "boards": [
                {"ats": "greenhouse", "board": "exampleco"},
                {"ats": "lever", "board": "exampleco"},
                {"ats": "ashby", "board": "exampleco"},
            ],
        }
    ),
    CompanyEntry.model_validate(
        {"name": "Gone Co", "boards": [{"ats": "greenhouse", "board": "goneco"}]}
    ),
)
QUERY = DiscoveryQuery(companies=COMPANIES)
ROUTES: dict[str, Any] = {
    GH.format("exampleco"): GREENHOUSE_BOARD,
    LV.format("exampleco"): LEVER_BOARD,
    AB.format("exampleco"): ASHBY_BOARD,
}


def ctx(
    source: Any,
    clock: FixedClock,
    routes: dict[str, Any] | None = None,
    notes: list[Any] | None = None,
) -> Any:
    sink = notes if notes is not None else []
    return build_context(
        source,
        run_id="run-1",
        http=RouterHttp(routes if routes is not None else ROUTES),
        secrets=EnvSecretProvider({}),
        clock=clock,
        notify=lambda event, **data: sink.append((event, data)),
    )


@pytest.mark.parametrize("source", [GreenhouseSource(), LeverSource(), AshbySource()])
def test_contract(source: Any, clock: FixedClock) -> None:
    drafts = assert_source_contract(source, ctx(source, clock), QUERY)
    assert all(d.company == "Example Co" for d in drafts)


def test_manifests_record_terms_review() -> None:
    for source in (GreenhouseSource(), LeverSource(), AshbySource()):
        m = source.manifest
        assert m.terms_url is not None and m.terms_reviewed_on is not None
        assert m.respects_robots_txt and m.max_requests_per_second <= 1
        assert m.application.value == "HUMAN_ASSISTED"  # you apply; JobPilot never submits


def test_greenhouse_normalization(clock: FixedClock) -> None:
    source = GreenhouseSource()
    raws = list(source.discover(QUERY, ctx(source, clock)))
    assert [r.source_job_id for r in raws] == ["5001", "5002"]  # entry without id skipped
    fde, ae = (source.normalize(r) for r in raws)
    assert fde.title == "Forward Deployed Engineer"
    assert fde.location == "Bengaluru, India"
    assert (
        fde.description
        == "About the role\n\nWork with customers.\n\n• Python and SQL\n• 0-1 years of experience"
    )
    assert fde.requisition_id == "R-1234"
    assert fde.posted_at == datetime(2026, 9, 28, 13, 0, tzinfo=UTC)
    assert fde.source_metadata["departments"] == ["Engineering"]
    assert ae.requisition_id is None  # "See Opening ID" is prose, not an id
    assert fde.company == ae.company == "Example Co"  # configured name, not the board title
    assert fde.source_metadata["board_name"] == "Example Co Job Board"


def test_lever_normalization(clock: FixedClock) -> None:
    source = LeverSource()
    intern, swe = (source.normalize(r) for r in source.discover(QUERY, ctx(source, clock)))
    assert intern.employment_type == EmploymentType.INTERNSHIP  # "Trainee"
    assert intern.remote_status == RemoteStatus.HYBRID
    assert intern.location == "Bangalore, Karnataka"
    assert intern.application_url.endswith("/apply")  # type: ignore[union-attr]
    assert intern.salary is not None and intern.salary.period == SalaryPeriod.MONTH
    assert "What you will need\n• Python\n• 2027 batch" in (intern.description or "")
    assert intern.posted_at is not None and intern.posted_at.tzinfo is not None
    assert swe.employment_type == EmploymentType.FULL_TIME  # "Full Time Employee"
    assert swe.remote_status == RemoteStatus.REMOTE
    assert swe.salary is None


def test_ashby_normalization_and_unlisted_skipped(clock: FixedClock) -> None:
    source = AshbySource()
    raws = list(source.discover(QUERY, ctx(source, clock)))
    assert [r.source_job_id for r in raws] == ["c3c3-0001", "c3c3-0003"]
    pe, intern = (source.normalize(r) for r in raws)
    assert pe.location == "Bengaluru / Remote - India"
    assert pe.remote_status == RemoteStatus.HYBRID
    assert pe.employment_type == EmploymentType.FULL_TIME
    assert pe.salary is not None and (pe.salary.min_amount, pe.salary.currency) == (1800000, "INR")
    assert intern.employment_type == EmploymentType.INTERNSHIP
    assert intern.remote_status == RemoteStatus.REMOTE
    assert intern.description == "• PyTorch"  # from HTML when no plain text


def test_missing_board_is_reported_and_others_continue(clock: FixedClock) -> None:
    notes: list[Any] = []
    source = GreenhouseSource()
    raws = list(source.discover(QUERY, ctx(source, clock, notes=notes)))
    assert len(raws) == 2  # exampleco still delivered
    event, data = notes[0]
    assert event == "source.board.failed"
    assert (data["board"], data["company"]) == ("goneco", "Gone Co")


def test_all_boards_failing_fails_the_source(clock: FixedClock) -> None:
    source = LeverSource()
    with pytest.raises(SourceError, match="all 1 lever boards failed"):
        list(source.discover(QUERY, ctx(source, clock, routes={})))


def test_transient_error_is_raised_for_retry(clock: FixedClock) -> None:
    source = AshbySource()
    routes = {AB.format("exampleco"): TransientSourceError("HTTP 503")}
    with pytest.raises(TransientSourceError):
        list(source.discover(QUERY, ctx(source, clock, routes=routes)))


def test_bad_shape_is_a_board_failure(clock: FixedClock) -> None:
    notes: list[Any] = []
    source = GreenhouseSource()
    routes = {GH.format("exampleco"): {"unexpected": True}, GH.format("goneco"): GREENHOUSE_BOARD}
    raws = list(source.discover(QUERY, ctx(source, clock, routes=routes, notes=notes)))
    assert len(raws) == 2
    assert "not a list" in notes[0][1]["message"]


def test_no_boards_configured(clock: FixedClock) -> None:
    notes: list[Any] = []
    source = AshbySource()
    assert list(source.discover(DiscoveryQuery(), ctx(source, clock, notes=notes))) == []
    assert notes[0][0] == "source.no_targets"


def test_board_tokens_are_url_encoded(clock: FixedClock) -> None:
    http = RouterHttp({})
    source = LeverSource()
    query = DiscoveryQuery(
        companies=(
            CompanyEntry.model_validate(
                {"name": "X", "boards": [{"ats": "lever", "board": "a.b-c"}]}
            ),
        )
    )
    c = build_context(source, run_id="r", http=http, secrets=EnvSecretProvider({}), clock=clock)
    with pytest.raises(SourceError):
        list(source.discover(query, c))
    assert http.calls[0][0] == LV.format("a.b-c")


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Full Time Employee", EmploymentType.FULL_TIME),
        ("Full-time", EmploymentType.FULL_TIME),
        ("Internship", EmploymentType.INTERNSHIP),
        ("Trainee", EmploymentType.INTERNSHIP),
        ("Part Time", EmploymentType.PART_TIME),
        ("Contractor", EmploymentType.CONTRACT),
        ("Graduate Programme", EmploymentType.NEW_GRAD),
        ("Something else", EmploymentType.UNKNOWN),
        (None, EmploymentType.UNKNOWN),
    ],
)
def test_employment_from_text(label: str | None, expected: EmploymentType) -> None:
    assert employment_from_text(label) == expected


def test_clean_requisition() -> None:
    assert clean_requisition("R-1234") == "R-1234"
    assert clean_requisition("See Opening ID") is None
    assert clean_requisition(None) is None


def test_catalog_and_http_factory() -> None:
    registry = default_registry()
    assert registry.keys == frozenset({"greenhouse", "lever", "ashby"})
    build = polite_http_factory(HttpSettings(default_max_requests_per_second=2))
    client = build(LeverSource().manifest, SourceSettings(enabled=True))
    assert client._min_interval == 1.0  # the manifest's 1 rps beats the global 2 rps
    client.close()
