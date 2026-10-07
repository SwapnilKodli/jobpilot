"""Canonical enumerations shared across the system.

Values are stored verbatim in the database, so renaming a member is a migration.
"""

from __future__ import annotations

from enum import StrEnum


class RemoteStatus(StrEnum):
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"
    REMOTE = "REMOTE"
    UNKNOWN = "UNKNOWN"


class EmploymentType(StrEnum):
    FULL_TIME = "FULL_TIME"
    NEW_GRAD = "NEW_GRAD"
    INTERNSHIP = "INTERNSHIP"
    CONTRACT = "CONTRACT"
    PART_TIME = "PART_TIME"
    UNKNOWN = "UNKNOWN"


class SalaryPeriod(StrEnum):
    YEAR = "YEAR"
    MONTH = "MONTH"
    HOUR = "HOUR"


class JobStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    SCREENED = "SCREENED"
    SHORTLISTED = "SHORTLISTED"
    DISMISSED = "DISMISSED"
    EXPIRED = "EXPIRED"


class ApplicationStatus(StrEnum):
    MATERIALS_PENDING = "MATERIALS_PENDING"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    APPROVED = "APPROVED"
    USER_REJECTED = "USER_REJECTED"
    SAVED_FOR_LATER = "SAVED_FOR_LATER"
    SKIPPED = "SKIPPED"
    APPLICATION_OPENED = "APPLICATION_OPENED"
    BLOCKED_NEEDS_HUMAN = "BLOCKED_NEEDS_HUMAN"
    SUBMITTED = "SUBMITTED"
    INTERVIEWING = "INTERVIEWING"
    OFFER = "OFFER"
    EMPLOYER_REJECTED = "EMPLOYER_REJECTED"
    NO_RESPONSE = "NO_RESPONSE"
    WITHDRAWN = "WITHDRAWN"


class ApprovalStatus(StrEnum):
    """Derived view of ApplicationStatus; never stored."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    DEFERRED = "DEFERRED"


class Actor(StrEnum):
    """Who caused a state change. Job sources are deliberately not an actor."""

    USER = "USER"
    SYSTEM = "SYSTEM"


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


class SourceOutcome(StrEnum):
    """How one source's part of a run ended."""

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    SKIPPED = "SKIPPED"  # disabled, not implemented, not configured, or not in the profile
    NEEDS_HUMAN = "NEEDS_HUMAN"  # login wall / CAPTCHA / MFA: stopped, never bypassed


class RunTrigger(StrEnum):
    MANUAL = "MANUAL"
    SCHEDULED = "SCHEDULED"
    IMPORT = "IMPORT"


class EventLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


# ------------------------------------------------------------------- outreach (Engine B)


class OutreachMessageStatus(StrEnum):
    DRAFT = "DRAFT"
    NEEDS_REWORK = "NEEDS_REWORK"  # failed the quality gate; never sendable as-is
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    APPROVED = "APPROVED"
    SENT = "SENT"
    CANCELLED = "CANCELLED"


class ContactStatus(StrEnum):
    """Where the conversation with one person stands."""

    NOT_CONTACTED = "NOT_CONTACTED"
    CONTACTED = "CONTACTED"
    FOLLOW_UP_DUE = "FOLLOW_UP_DUE"
    REPLIED = "REPLIED"
    INTERESTED = "INTERESTED"
    MEETING = "MEETING"
    REFERRED = "REFERRED"
    NOT_NOW = "NOT_NOW"
    NEGATIVE = "NEGATIVE"
    NO_RESPONSE = "NO_RESPONSE"
    BOUNCED = "BOUNCED"
    OPTED_OUT = "OPTED_OUT"
    CLOSED = "CLOSED"


class TargetStatus(StrEnum):
    NEW = "NEW"
    RESEARCHED = "RESEARCHED"
    NEEDS_CONTACT = "NEEDS_CONTACT"  # worth contacting; no sourced contact yet
    READY = "READY"  # brief + contact + draft exist
    CONTACTED = "CONTACTED"
    CLOSED = "CLOSED"
    DO_NOT_CONTACT = "DO_NOT_CONTACT"


class ReplyClass(StrEnum):
    INTERESTED = "INTERESTED"
    MEETING_REQUEST = "MEETING_REQUEST"
    QUESTION = "QUESTION"
    REFERRAL = "REFERRAL"
    NOT_INTERESTED = "NOT_INTERESTED"
    NOT_NOW = "NOT_NOW"
    OUT_OF_OFFICE = "OUT_OF_OFFICE"
    AUTOMATED = "AUTOMATED"
    OPT_OUT = "OPT_OUT"
    OTHER = "OTHER"
