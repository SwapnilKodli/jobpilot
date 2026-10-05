"""Shared fixtures. Tests are offline and deterministic."""

from __future__ import annotations

import socket
from datetime import UTC, datetime
from typing import Any

import pytest

from jobpilot.domain.clock import FixedClock

T0 = datetime(2026, 10, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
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
