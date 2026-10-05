"""Run and event recording — the persistent trace behind every pipeline summary."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import EventLevel, RunStatus, RunTrigger
from jobpilot.domain.errors import NotFoundError, PreconditionFailed, SourceError
from jobpilot.observability.metrics import PipelineMetrics
from jobpilot.security.redaction import REDACTOR, Redactor
from jobpilot.storage.models import AgentEvent, AgentRun


class RunRecorder:
    def __init__(self, session: Session, clock: Clock, redactor: Redactor = REDACTOR) -> None:
        self._s = session
        self._clock = clock
        self._redactor = redactor

    def start(
        self,
        component: str,
        trigger: RunTrigger,
        *,
        run_id: str | None = None,
        search_profile_id: str | None = None,
        parent_run_id: str | None = None,
        config_hash: str | None = None,
    ) -> AgentRun:
        run = AgentRun(
            component=component,
            trigger=trigger,
            status=RunStatus.RUNNING,
            search_profile_id=search_profile_id,
            parent_run_id=parent_run_id,
            config_hash=config_hash,
            started_at=self._clock.now(),
        )
        if run_id:
            run.id = run_id
        self._s.add(run)
        self._s.flush()
        self.event(run.id, "run.started", component=component)
        return run

    def event(
        self,
        run_id: str,
        event: str,
        *,
        level: EventLevel = EventLevel.INFO,
        component: str | None = None,
        correlation_id: str | None = None,
        job_id: str | None = None,
        **data: Any,
    ) -> AgentEvent:
        run = self._get(run_id)
        seq = (
            self._s.scalar(select(func.max(AgentEvent.seq)).where(AgentEvent.run_id == run_id)) or 0
        ) + 1
        record = AgentEvent(
            run_id=run_id,
            seq=seq,
            at=self._clock.now(),
            level=level,
            component=component or run.component,
            event=event,
            correlation_id=correlation_id,
            job_id=job_id,
            data=self._redactor.redact(data),
        )
        self._s.add(record)
        self._s.flush()
        return record

    def error(
        self,
        run_id: str,
        exc: BaseException,
        *,
        component: str | None = None,
        attempt: int = 1,
        correlation_id: str | None = None,
        **data: Any,
    ) -> AgentEvent:
        retryable = exc.retryable if isinstance(exc, SourceError) else False
        return self.failure(
            run_id,
            "error",
            error_type=type(exc).__name__,
            message=str(exc),
            retryable=retryable,
            attempt=attempt,
            component=component,
            correlation_id=correlation_id,
            **data,
        )

    def failure(
        self,
        run_id: str,
        event: str,
        *,
        error_type: str,
        message: str,
        retryable: bool = False,
        attempt: int | None = None,
        component: str | None = None,
        correlation_id: str | None = None,
        **data: Any,
    ) -> AgentEvent:
        """Record an error that is already summarised (e.g. a source's final failure)."""
        record = self.event(
            run_id,
            event,
            level=EventLevel.ERROR,
            component=component,
            correlation_id=correlation_id,
            message=message,
            **data,
        )
        record.error_type = error_type
        record.retryable = retryable
        record.attempt = attempt
        run = self._get(run_id)
        run.error_count += 1
        self._s.flush()
        return record

    def finish(self, run_id: str, status: RunStatus, metrics: BaseModel | None = None) -> AgentRun:
        if status == RunStatus.RUNNING:
            raise ValueError("finish() needs a terminal status")
        run = self._get(run_id)
        if run.status != RunStatus.RUNNING:
            raise PreconditionFailed(f"run {run_id} already finished ({run.status})")
        if metrics is not None:
            run.metrics = self._redactor.redact(metrics.model_dump(mode="json"))
        run.status = status
        run.finished_at = self._clock.now()
        self._s.flush()
        self.event(run_id, "run.finished", status=status.value)
        return run

    def exists(self, run_id: str) -> bool:
        return self._s.get(AgentRun, run_id) is not None

    def metrics(self, run_id: str) -> PipelineMetrics:
        return PipelineMetrics.model_validate(self._get(run_id).metrics or {})

    def _get(self, run_id: str) -> AgentRun:
        run = self._s.get(AgentRun, run_id)
        if run is None:
            raise NotFoundError(f"run {run_id} not found")
        return run
