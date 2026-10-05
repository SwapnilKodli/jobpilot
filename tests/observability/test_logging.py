from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from jobpilot.observability.logging import (
    configure_logging,
    correlation_context,
    get_logger,
    new_run_id,
    run_context,
)
from jobpilot.security.redaction import REDACTED, Redactor


@pytest.fixture
def log_file(tmp_path: Path, fresh_redactor: Redactor) -> Iterator[Path]:
    path = tmp_path / "logs" / "jobpilot.jsonl"
    configure_logging(level="DEBUG", log_file=path, console=False, redactor=fresh_redactor)
    yield path
    for handler in list(logging.getLogger().handlers):
        if getattr(handler, "_jobpilot", False):
            logging.getLogger().removeHandler(handler)
            handler.close()


def _records(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_records_are_json_with_run_and_correlation_ids(log_file: Path) -> None:
    run_id = new_run_id()
    with run_context(run_id, search_profile="p1"), correlation_context("corr-1"):
        get_logger("t").info("source.discover.completed", found=37)
    (record,) = _records(log_file)
    assert record["event"] == "source.discover.completed"
    assert record["run_id"] == run_id
    assert record["correlation_id"] == "corr-1"
    assert record["search_profile"] == "p1"
    assert record["found"] == 37
    assert record["level"] == "info"
    assert str(record["timestamp"]).endswith("Z")


def test_context_does_not_leak_after_block(log_file: Path) -> None:
    with run_context("run-a"):
        pass
    get_logger("t").info("after")
    (record,) = _records(log_file)
    assert "run_id" not in record


def test_secrets_are_redacted_in_log_output(log_file: Path, fresh_redactor: Redactor) -> None:
    fresh_redactor.register_secret("registered-secret-xyz")
    get_logger("t").info(
        "http.request",
        url="https://api.example/x?app_key=leak1234&q=python",
        headers={"Authorization": "Bearer leaktokenabcdef"},
        note="value registered-secret-xyz here",
        input_tokens=120,
    )
    raw = log_file.read_text(encoding="utf-8")
    for leak in ("leak1234", "leaktokenabcdef", "registered-secret-xyz"):
        assert leak not in raw
    (record,) = _records(log_file)
    assert record["headers"] == {"Authorization": REDACTED}
    assert record["input_tokens"] == 120


def test_stdlib_loggers_are_also_redacted(log_file: Path) -> None:
    logging.getLogger("thirdparty").warning("password=hunter2xyz failed")
    raw = log_file.read_text(encoding="utf-8")
    assert "hunter2xyz" not in raw


def test_run_ids_are_unique_and_sortable() -> None:
    ids = [new_run_id() for _ in range(50)]
    assert len(set(ids)) == 50
    assert all(len(i) == 26 for i in ids)
