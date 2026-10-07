"""Application executors: what JobPilot may do once you approve an application.

    ApplicationExecutor
    ├── APIExecutor            AUTOMATED: the platform's API officially accepts applications
    ├── HumanAssistedExecutor  HUMAN_ASSISTED: prepares everything, opens the page; you submit
    ├── ManualExecutor         MANUAL_ONLY: a copy-ready handoff checklist; you do every step
    └── UnsupportedExecutor    nothing legitimate is possible; says so

None of them bypass anything. An executor that meets a CAPTCHA, MFA, unexpected
verification or a restriction returns BLOCKED with the blocker, and control goes back to
you. V0 ships no APIExecutor implementation because no supported source offers one to
candidates; the interface exists so one can be added per platform.
"""

from __future__ import annotations

import re
import webbrowser
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from jobpilot.sources.base import AutomationLevel


class ExecutionStatus(StrEnum):
    COMPLETED = "COMPLETED"  # the platform accepted the application
    NEEDS_USER = "NEEDS_USER"  # prepared/opened; you finish it
    BLOCKED = "BLOCKED"  # stopped at CAPTCHA/MFA/verification/restriction
    UNSUPPORTED = "UNSUPPORTED"
    FAILED = "FAILED"


class ExecutionRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    application_id: str
    job_title: str
    company: str
    source: str
    application_url: str | None
    channel: AutomationLevel
    resume_file: str | None = None
    answers: list[dict[str, Any]] = Field(default_factory=list)
    cover_letter: str | None = None
    recruiter_message: str | None = None
    candidate: dict[str, str] = Field(default_factory=dict)  # name/email/phone/links only


class ExecutionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    executor: str
    action_taken: str
    status: ExecutionStatus
    fields_completed: list[str] = Field(default_factory=list)
    fields_requiring_input: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    next_action: str
    handoff_path: str | None = None
    at: datetime


class ApplicationExecutor(Protocol):
    name: str

    def execute(self, request: ExecutionRequest, now: datetime) -> ExecutionResult: ...


_FIELDS = ["name", "email", "phone", "resume", "links", "application questions"]


def write_handoff(request: ExecutionRequest, directory: Path) -> Path:
    """A copy-ready checklist for finishing the application yourself."""
    directory.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", f"{request.company}-{request.job_title}".lower()).strip("-")
    path = directory / f"{slug[:60]}-{request.application_id[-6:]}.md"
    c = request.candidate
    lines = [
        f"# {request.job_title} — {request.company}",
        "",
        f"Apply here: {request.application_url or '(no application URL — check the posting)'}",
        f"Resume to upload: {request.resume_file or '(no resume variant configured)'}",
        "",
        "## Your details",
        *[f"- {k}: {v}" for k, v in c.items() if v],
        "",
        "## Application questions (approved answers)",
    ]
    for item in request.answers:
        lines += [f"### {item.get('question', '')}", str(item.get("answer", "")), ""]
    if request.cover_letter:
        lines += ["## Cover letter", request.cover_letter, ""]
    if request.recruiter_message:
        lines += ["## Short recruiter message", request.recruiter_message, ""]
    lines += [
        "## Rules",
        "- If the site shows a CAPTCHA, MFA or a verification step, complete it yourself.",
        "- Only submit answers you have approved; nothing here may be embellished.",
        f"- When done: `jobpilot done {request.application_id[:10]}`",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class ManualExecutor:
    name = "manual"

    def __init__(self, handoff_dir: Path) -> None:
        self._dir = handoff_dir

    def execute(self, request: ExecutionRequest, now: datetime) -> ExecutionResult:
        path = write_handoff(request, self._dir)
        return ExecutionResult(
            executor=self.name,
            action_taken="prepared a copy-ready handoff checklist",
            status=ExecutionStatus.NEEDS_USER,
            fields_requiring_input=_FIELDS,
            next_action=f"Open {path.name}, apply on the company site, then mark it done",
            handoff_path=str(path),
            at=now,
        )


class HumanAssistedExecutor:
    """Prepares the handoff and opens the application page in your own browser.
    It does not fill or submit forms (browser-assisted filling is a later phase)."""

    name = "human_assisted"

    def __init__(
        self,
        handoff_dir: Path,
        *,
        open_browser: bool = True,
        opener: Callable[[str], Any] = webbrowser.open,
    ) -> None:
        self._dir = handoff_dir
        self._open = open_browser
        self._opener = opener

    def execute(self, request: ExecutionRequest, now: datetime) -> ExecutionResult:
        path = write_handoff(request, self._dir)
        opened = False
        if self._open and request.application_url:
            opened = bool(self._opener(request.application_url))
        action = (
            "opened the application page and prepared answers"
            if opened
            else ("prepared answers (open the application link yourself)")
        )
        return ExecutionResult(
            executor=self.name,
            action_taken=action,
            status=ExecutionStatus.NEEDS_USER,
            fields_requiring_input=_FIELDS,
            next_action="Paste the approved answers, upload the resume, submit, then mark it done",
            handoff_path=str(path),
            at=now,
        )


class APIExecutor:
    """Base for platforms that officially accept applications by API. Subclasses implement
    ``submit``; it must raise ``ExecutionBlocked`` instead of working around any check."""

    name = "api"

    def submit(self, request: ExecutionRequest) -> list[str]:  # returns fields completed
        raise NotImplementedError

    def execute(self, request: ExecutionRequest, now: datetime) -> ExecutionResult:
        try:
            fields = self.submit(request)
        except ExecutionBlocked as exc:
            return ExecutionResult(
                executor=self.name,
                action_taken="stopped before submitting",
                status=ExecutionStatus.BLOCKED,
                blockers=[str(exc)],
                next_action="Complete the verification yourself; JobPilot will not bypass it",
                at=now,
            )
        return ExecutionResult(
            executor=self.name,
            action_taken="submitted the application through the platform API",
            status=ExecutionStatus.COMPLETED,
            fields_completed=fields,
            next_action="Track for a response",
            at=now,
        )


class ExecutionBlocked(Exception):
    """Raised by an executor at a CAPTCHA, MFA, verification or restriction."""


class UnsupportedExecutor:
    name = "unsupported"

    def execute(self, request: ExecutionRequest, now: datetime) -> ExecutionResult:
        return ExecutionResult(
            executor=self.name,
            action_taken="nothing (no permitted way to act on this application)",
            status=ExecutionStatus.UNSUPPORTED,
            next_action="Apply through the company's own channel",
            at=now,
        )


class ExecutorRouter:
    """Picks the executor for a channel; API executors are registered per source."""

    def __init__(
        self,
        handoff_dir: Path,
        *,
        api_executors: dict[str, ApplicationExecutor] | None = None,
        open_browser: bool = True,
        opener: Callable[[str], Any] = webbrowser.open,
    ) -> None:
        self._api = api_executors or {}
        self._assisted = HumanAssistedExecutor(
            handoff_dir, open_browser=open_browser, opener=opener
        )
        self._manual = ManualExecutor(handoff_dir)
        self._unsupported = UnsupportedExecutor()

    def select(self, channel: AutomationLevel, source: str, has_url: bool) -> ApplicationExecutor:
        if channel == AutomationLevel.AUTOMATED and source in self._api:
            return self._api[source]
        if not has_url:
            return self._manual if channel != AutomationLevel.AUTOMATED else self._unsupported
        if channel in (AutomationLevel.AUTOMATED, AutomationLevel.HUMAN_ASSISTED):
            return self._assisted  # no API executor registered: fall back to assisting you
        return self._manual
