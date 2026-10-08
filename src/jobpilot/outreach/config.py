"""Outreach configuration (config/outreach.yaml)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from jobpilot.config.loader import read_yaml
from jobpilot.pipeline.normalize import fold
from jobpilot.security.secrets import validate_secret_name


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TargetingConfig(_Model):
    min_target_score: float = Field(default=50, ge=0, le=100)
    min_job_score: float = Field(
        default=55,
        ge=0,
        le=100,
        description="A company becomes a target when it has an "
        "unblocked job scoring at least this much",
    )
    require_proof_overlap: bool = True
    one_contact_per_company: bool = True
    max_drafts_per_run: int = Field(default=10, ge=0, le=100)
    person_priority: tuple[str, ...] = (
        "founder", "co-founder", "ceo", "cto", "cpo", "head of product", "vp engineering",
        "director", "hiring manager", "recruiter",
    )  # fmt: skip

    @field_validator("person_priority")
    @classmethod
    def _fold(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(fold(x) for x in v)


class QualityConfig(_Model):
    threshold: float = Field(default=75, ge=0, le=100)
    min_words: int = 60
    max_words: int = 150
    hard_max_words: int = 220
    follow_up_min_words: int = 20
    follow_up_max_words: int = 90
    max_sentence_words: int = 32
    subject_max_words: int = 9
    max_links: int = 2
    max_similarity: float = Field(default=0.6, ge=0, le=1)
    banned_phrases: tuple[str, ...] = ()
    spam_phrases: tuple[str, ...] = ()
    allowed_acronyms: tuple[str, ...] = ()


class CadenceConfig(_Model):
    follow_up_days: tuple[int, ...] = (3, 7)


class SmtpConfig(_Model):
    host: str = "smtp.gmail.com"
    port: int = 465
    username: str | None = None
    password_secret: str = "smtp/password"  # noqa: S105 - a keyring name, not a value

    @field_validator("password_secret")
    @classmethod
    def _secret(cls, v: str) -> str:
        return validate_secret_name(v)


class SenderConfig(_Model):
    kind: Literal["outbox", "smtp"] = "outbox"
    smtp: SmtpConfig = SmtpConfig()


_DEFAULT_CTAS: dict[str, tuple[str, ...]] = {
    "A": ("Would this be useful to explore?",),
    "B": ("Would it be worth a short conversation?",),
    "C": ("Is this something you're thinking about?",),
    "D": ("Worth a conversation?",),
    "follow_up": ("Would it be worth a short conversation?",),
}


class OutreachConfig(_Model):
    targeting: TargetingConfig = TargetingConfig()
    quality: QualityConfig = QualityConfig()
    cadence: CadenceConfig = CadenceConfig()
    ctas: dict[str, tuple[str, ...]] = Field(default_factory=lambda: dict(_DEFAULT_CTAS))
    sender: SenderConfig = SenderConfig()


def load_outreach_config(path: Path) -> OutreachConfig:
    """config/outreach.yaml; defaults when the file does not exist."""
    return OutreachConfig.model_validate(read_yaml(path, required=False))
