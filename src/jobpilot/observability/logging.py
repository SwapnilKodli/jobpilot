"""Structured JSON logging with run/correlation ids and mandatory redaction.

Every record passes through the redactor as the last step before rendering, so no
call site can forget it. Use stable dotted event names (``source.discover.completed``),
not prose, so logs are queryable.

    configure_logging(level="INFO", log_file=Path("data/logs/jobpilot.jsonl"))
    log = get_logger(__name__)
    with run_context(new_run_id()):
        log.info("run.started", search_profile="product-fde")
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import structlog

from jobpilot.domain.ids import new_id
from jobpilot.security.redaction import REDACTOR, Redactor


def new_run_id() -> str:
    return new_id()


def new_correlation_id() -> str:
    return new_id()


def redaction_processor(redactor: Redactor = REDACTOR) -> structlog.types.Processor:
    def _process(
        _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
    ) -> MutableMapping[str, Any]:
        redacted: MutableMapping[str, Any] = redactor.redact(dict(event_dict))
        return redacted

    return _process


def _shared_processors(redactor: Redactor) -> list[structlog.types.Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.format_exc_info,
        redaction_processor(redactor),  # always last before rendering
    ]


def configure_logging(
    level: str = "INFO",
    log_file: Path | None = None,
    console: bool = True,
    redactor: Redactor = REDACTOR,
) -> None:
    """Configure structlog + stdlib logging. Safe to call more than once."""
    shared = _shared_processors(redactor)
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(sort_keys=True, default=str),
        ],
    )
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_jobpilot", False):
            root.removeHandler(handler)
            handler.close()
    handlers: list[logging.Handler] = []
    if console:
        handlers.append(logging.StreamHandler(sys.stderr))
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(formatter)
        handler._jobpilot = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    root.setLevel(level.upper())


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.stdlib.get_logger(name)
    return logger


@contextmanager
def run_context(run_id: str, **extra: Any) -> Iterator[str]:
    """Bind `run_id` (and extras) to every log record emitted inside the block."""
    with structlog.contextvars.bound_contextvars(run_id=run_id, **extra):
        yield run_id


@contextmanager
def correlation_context(correlation_id: str | None = None) -> Iterator[str]:
    """Bind a correlation id, e.g. one per job flowing through the pipeline."""
    cid = correlation_id or new_correlation_id()
    with structlog.contextvars.bound_contextvars(correlation_id=cid):
        yield cid
