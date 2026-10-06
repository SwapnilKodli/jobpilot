"""Run one source's discovery with health check, retries, timeout and result cap.

The executor has no database access. It returns a ``SourceExecution`` (listings plus
outcome); persistence happens afterwards in the manager. That split keeps rate limiting
and debugging simple today (sources run one after another) and lets a future version
run executions in parallel without touching the pipeline.

Retry policy:
* ``TransientSourceError`` (timeouts, 429, 5xx — anything with ``retryable=True``) is
  retried with exponential backoff up to ``max_attempts``.
* ``HumanActionRequired`` (login wall, CAPTCHA, MFA) stops immediately: NEEDS_HUMAN.
* Any other exception fails the source immediately; retrying a bug doesn't help.
* A timeout is retried only if ``retry_on_timeout`` is set.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from jobpilot.config.settings import RetrySettings
from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import EventLevel, SourceOutcome
from jobpilot.domain.errors import HumanActionRequired, SourceError
from jobpilot.security.redaction import REDACTOR, Redactor
from jobpilot.sources.base import (
    DiscoveryQuery,
    HealthState,
    JobSource,
    RawListing,
    SourceContext,
)

EventSink = Callable[..., None]  # (event: str, *, level: EventLevel, **data) -> None


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    timeout_seconds: float
    max_attempts: int
    max_results: int
    retry: RetrySettings


@dataclass(slots=True)
class SourceExecution:
    source: str
    outcome: SourceOutcome
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    attempts: int = 0
    listings: list[RawListing] = field(default_factory=list)
    error_type: str | None = None
    error: str | None = None
    skip_reason: str | None = None
    errors: int = 0


class DiscoveryTimeout(Exception):
    pass


def _collect(
    source: JobSource, query: DiscoveryQuery, ctx: SourceContext, limits: ExecutionLimits
) -> list[RawListing]:
    """Drain ``discover`` in a daemon thread so a hung source can be abandoned.

    A daemon thread cannot block process exit. The abandoned thread may keep running
    until its own I/O times out (the HTTP client enforces per-request timeouts); its
    results are discarded.
    """
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["listings"] = list(
                itertools.islice(source.discover(query, ctx), limits.max_results)
            )
        except BaseException as exc:  # re-raised in the caller's thread
            box["error"] = exc

    worker = threading.Thread(target=target, name=f"discover-{source.manifest.key}", daemon=True)
    worker.start()
    worker.join(limits.timeout_seconds)
    if worker.is_alive():
        raise DiscoveryTimeout(f"no result within {limits.timeout_seconds:g}s")
    if "error" in box:
        raise box["error"]
    listings: list[RawListing] = box["listings"]
    return listings


class SourceExecutor:
    def __init__(
        self,
        clock: Clock,
        sleep: Callable[[float], None] = time.sleep,
        emit: EventSink | None = None,
        redactor: Redactor = REDACTOR,
    ) -> None:
        self._redactor = redactor
        self._clock = clock
        self._sleep = sleep
        self._emit: EventSink = emit or (lambda *_a, **_k: None)

    def execute(
        self,
        source: JobSource,
        query: DiscoveryQuery,
        ctx: SourceContext,
        limits: ExecutionLimits,
    ) -> SourceExecution:
        key = source.manifest.key
        started_at = self._clock.now()
        t0 = time.perf_counter()

        def done(outcome: SourceOutcome, **kw: Any) -> SourceExecution:
            # Exception text can contain credentials (a URL with a key, an auth header).
            for text_field in ("error", "skip_reason"):
                if kw.get(text_field):
                    kw[text_field] = self._redactor.redact_text(str(kw[text_field]))
            return SourceExecution(
                source=key,
                outcome=outcome,
                started_at=started_at,
                finished_at=self._clock.now(),
                duration_seconds=round(time.perf_counter() - t0, 3),
                **kw,
            )

        # --- health check: decides whether discovery is attempted at all
        try:
            health = source.health_check(ctx)
        except Exception as exc:  # a broken health check should not hide a working source
            self._emit(
                "source.health.error",
                level=EventLevel.WARNING,
                source=key,
                error_type=type(exc).__name__,
                message=str(exc),
            )
        else:
            if health.state == HealthState.NOT_CONFIGURED:
                reason = "not configured" + (f": {health.detail}" if health.detail else "")
                return done(SourceOutcome.SKIPPED, skip_reason=reason)
            if health.state == HealthState.NEEDS_HUMAN:
                return done(
                    SourceOutcome.NEEDS_HUMAN, error=health.detail, error_type="HumanActionRequired"
                )
            if health.state == HealthState.UNAVAILABLE:
                return done(
                    SourceOutcome.FAILED, error=health.detail, error_type="Unavailable", errors=1
                )

        errors = 0
        attempt = 0
        server_wait: float | None = None  # Retry-After from the last failure, if any
        for attempt in range(1, limits.max_attempts + 1):
            delay = limits.retry.delay_before(attempt)
            if server_wait is not None and attempt > 1:
                delay = max(delay, min(server_wait, limits.retry.max_backoff_seconds))
            if delay > 0:
                self._emit(
                    "source.retry.wait",
                    level=EventLevel.INFO,
                    source=key,
                    attempt=attempt,
                    delay_seconds=delay,
                )
                self._sleep(delay)
            self._emit(
                "source.attempt.started", level=EventLevel.DEBUG, source=key, attempt=attempt
            )
            try:
                listings = _collect(source, query, ctx, limits)
                if len(listings) >= limits.max_results:
                    # Never truncate silently: everything past the cap was not read.
                    self._emit(
                        "source.result_cap_reached",
                        level=EventLevel.WARNING,
                        source=key,
                        max_results=limits.max_results,
                        message=f"stopped at max_results={limits.max_results}; raise it in "
                        "sources.yaml if this source returns whole job boards",
                    )
            except DiscoveryTimeout as exc:
                errors += 1
                self._emit(
                    "source.attempt.timed_out",
                    level=EventLevel.WARNING,
                    source=key,
                    attempt=attempt,
                    message=str(exc),
                )
                if limits.retry.retry_on_timeout and attempt < limits.max_attempts:
                    continue
                return done(
                    SourceOutcome.TIMED_OUT,
                    attempts=attempt,
                    error=str(exc),
                    error_type="DiscoveryTimeout",
                    errors=errors,
                )
            except HumanActionRequired as exc:
                errors += 1
                self._emit(
                    "source.needs_human",
                    level=EventLevel.WARNING,
                    source=key,
                    attempt=attempt,
                    message=str(exc),
                )
                return done(
                    SourceOutcome.NEEDS_HUMAN,
                    attempts=attempt,
                    error=str(exc),
                    error_type=type(exc).__name__,
                    errors=errors,
                )
            except Exception as exc:
                errors += 1
                retryable = isinstance(exc, SourceError) and exc.retryable
                self._emit(
                    "source.attempt.failed",
                    level=EventLevel.WARNING if retryable else EventLevel.ERROR,
                    source=key,
                    attempt=attempt,
                    error_type=type(exc).__name__,
                    retryable=retryable,
                    message=str(exc),
                )
                if retryable and attempt < limits.max_attempts:
                    server_wait = getattr(exc, "retry_after", None)
                    continue
                return done(
                    SourceOutcome.FAILED,
                    attempts=attempt,
                    error=str(exc),
                    error_type=type(exc).__name__,
                    errors=errors,
                )
            return done(SourceOutcome.SUCCEEDED, attempts=attempt, listings=listings, errors=errors)
        # Unreachable: the loop always returns; kept for type checkers.
        return done(
            SourceOutcome.FAILED, attempts=attempt, error="no attempts made", errors=errors
        )  # pragma: no cover
