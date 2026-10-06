"""Opt-in smoke tests against the real public APIs.

    JOBPILOT_LIVE_TESTS=1 uv run pytest tests/live -q

Uses the polite client (1 req/s, robots.txt, identifying User-Agent). Asserts only shape,
never specific postings, because boards change daily.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import pytest

from jobpilot.config.models import CompanyEntry, SourceSettings
from jobpilot.config.settings import HttpSettings
from jobpilot.domain.clock import SystemClock
from jobpilot.security.secrets import EnvSecretProvider
from jobpilot.sources.ats.ashby import AshbySource
from jobpilot.sources.ats.greenhouse import GreenhouseSource
from jobpilot.sources.ats.lever import LeverSource
from jobpilot.sources.base import DiscoveryQuery
from jobpilot.sources.http import polite_http_factory
from jobpilot.sources.registry import build_context

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("JOBPILOT_LIVE_TESTS") != "1", reason="set JOBPILOT_LIVE_TESTS=1"
    ),
]

BOARDS = [
    (GreenhouseSource(), "greenhouse", "groww"),
    (LeverSource(), "lever", "cred"),
    (AshbySource(), "ashby", "sarvam"),
]


@pytest.mark.parametrize(("source", "ats", "board"), BOARDS)
def test_live_board(source: Any, ats: str, board: str) -> None:
    company = CompanyEntry.model_validate({"name": board, "boards": [{"ats": ats, "board": board}]})
    http = polite_http_factory(HttpSettings())(source.manifest, SourceSettings(enabled=True))
    try:
        ctx = build_context(
            source, run_id="live", http=http, secrets=EnvSecretProvider({}), clock=SystemClock()
        )
        raws = list(source.discover(DiscoveryQuery(companies=(company,), max_results=50), ctx))
    finally:
        http.close()
    for raw in raws[:20]:
        draft = source.normalize(raw)
        assert draft.title and draft.job_url.startswith("https://")
        if draft.posted_at:
            assert draft.posted_at <= datetime.now(UTC)
