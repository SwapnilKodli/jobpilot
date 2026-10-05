"""Semantic validation beyond what ``JobDraft`` already enforces structurally.

Errors reject the listing (counted as invalid); warnings are recorded but kept.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from jobpilot.domain.clock import ensure_utc
from jobpilot.domain.jobs import JobDraft

MAX_FUTURE_SKEW: Final = timedelta(days=1)
_LETTER: Final = re.compile(r"[^\W\d_]")
_PLACEHOLDER_COMPANY: Final = re.compile(r"(?i)^(confidential|undisclosed|n/?a|unknown|company)$")


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    field: str
    message: str
    severity: Severity


def validate_draft(draft: JobDraft, now: datetime) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    def error(field: str, message: str) -> None:
        issues.append(ValidationIssue(field, message, Severity.ERROR))

    def warn(field: str, message: str) -> None:
        issues.append(ValidationIssue(field, message, Severity.WARNING))

    if not _LETTER.search(draft.title):
        error("title", "title contains no letters")
    if not _LETTER.search(draft.company):
        error("company", "company contains no letters")
    if draft.posted_at and draft.posted_at > ensure_utc(now) + MAX_FUTURE_SKEW:
        error("posted_at", f"posted_at {draft.posted_at.isoformat()} is in the future")
    if _PLACEHOLDER_COMPANY.match(draft.company.strip()):
        warn("company", f"company name looks like a placeholder: {draft.company!r}")
    if not draft.description:
        warn("description", "no description; skills and experience cannot be extracted")
    if not draft.location:
        warn("location", "no location stated")
    return issues


def is_valid(issues: list[ValidationIssue]) -> bool:
    return not any(i.severity == Severity.ERROR for i in issues)
