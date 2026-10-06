"""Shared fixtures. Tests are offline and deterministic."""

from __future__ import annotations

import socket
from datetime import UTC, datetime
from typing import Any

import pytest

from jobpilot.domain.clock import FixedClock

T0 = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("live"):
        return  # opt-in live tests (JOBPILOT_LIVE_TESTS=1) may use the network

    def guard(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("network access is disabled in tests")

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket, "create_connection", guard)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def fresh_redactor() -> Any:
    from jobpilot.security.redaction import Redactor

    return Redactor()


@pytest.fixture
def engine(tmp_path: Any) -> Any:
    from jobpilot.storage.db import create_schema, make_engine

    eng = make_engine(tmp_path / "test.db")
    create_schema(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Any) -> Any:
    from jobpilot.storage.db import make_session_factory

    factory = make_session_factory(engine)
    with factory() as s:
        yield s
