"""Source/company registry and search profiles (committed, non-secret configuration).

Companies are added by editing ``config/sources.yaml`` — never by changing code.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.pipeline.normalize import normalize_company_name

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_BOARD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AtsType(StrEnum):
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"


class CompanyBoard(_Model):
    """A company's public job board on an ATS, e.g. ``{ats: greenhouse, board: acme}``."""

    ats: AtsType
    board: str

    @field_validator("board")
    @classmethod
    def _board(cls, v: str) -> str:
        if not _BOARD.fullmatch(v):
            raise ValueError(f"invalid board token {v!r}")
        return v


class CompanyEntry(_Model):
    name: str = Field(min_length=1)
    website: HttpUrl | None = None
    careers_url: HttpUrl | None = None
    tags: tuple[str, ...] = ()
    tier: int | None = Field(default=None, ge=1, le=5, description="Your own 1-5 rating")
    boards: tuple[CompanyBoard, ...] = ()
    notes: str | None = None

    @property
    def normalized_name(self) -> str:
        return normalize_company_name(self.name)


class SourceSettings(_Model):
    """Per-source switches. Unset limits fall back to ``orchestrator`` in settings.yaml."""

    enabled: bool = False
    max_requests_per_second: float | None = Field(default=None, gt=0, le=2)
    timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    max_attempts: int | None = Field(default=None, ge=1, le=10)
    max_results: int | None = Field(default=None, ge=1, le=100_000)
    options: dict[str, Any] = Field(default_factory=dict)


class SourcesConfig(_Model):
    sources: dict[str, SourceSettings] = Field(default_factory=dict)
    companies: tuple[CompanyEntry, ...] = ()
    watchlists: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    @field_validator("sources", "watchlists")
    @classmethod
    def _slug_keys(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key in v:
            if not _SLUG.fullmatch(key):
                raise ValueError(f"invalid key {key!r}: use lowercase letters, digits, - and _")
        return v

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        seen: dict[str, str] = {}
        boards: set[tuple[AtsType, str]] = set()
        for company in self.companies:
            key = company.normalized_name
            if key in seen:
                raise ValueError(f"duplicate company {company.name!r} (same as {seen[key]!r})")
            seen[key] = company.name
            for board in company.boards:
                ident = (board.ats, board.board.lower())
                if ident in boards:
                    raise ValueError(f"board {board.ats}:{board.board} is listed twice")
                boards.add(ident)
        for name, members in self.watchlists.items():
            for member in members:
                if normalize_company_name(member) not in seen:
                    raise ValueError(f"watchlist {name!r} references unknown company {member!r}")
        return self

    def is_enabled(self, source_key: str) -> bool:
        settings = self.sources.get(source_key)
        return bool(settings and settings.enabled)

    def boards_for(self, ats: AtsType) -> list[tuple[CompanyEntry, CompanyBoard]]:
        return [(c, b) for c in self.companies for b in c.boards if b.ats == ats]

    def watchlist(self, name: str) -> list[CompanyEntry]:
        if name not in self.watchlists:
            raise KeyError(f"unknown watchlist {name!r}")
        wanted = {normalize_company_name(m) for m in self.watchlists[name]}
        return [c for c in self.companies if c.normalized_name in wanted]


class KeywordRules(_Model):
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


class SelectionPolicy(_Model):
    """How many jobs a search may shortlist. The limit caps the *pending* queue for this
    search (shortlisted, not yet decided), so re-running a search never piles up more."""

    min_score: float = Field(default=65, ge=0, le=100)
    max_application_packages: int = Field(default=5, ge=0, le=50)


class SearchProfileConfig(_Model):
    """A named search, e.g. "Product/FDE roles suitable for a CSE student graduating in 2027".

    Fields left empty fall back to the candidate profile's preferences at scoring time.
    """

    name: str
    description: str | None = None
    enabled: bool = True
    sources: tuple[str, ...] = ()
    roles: tuple[str, ...] = Field(default=(), description="Role keys from scoring.role_synonyms")
    keywords: KeywordRules = KeywordRules()
    locations: tuple[str, ...] = ()
    remote: tuple[RemoteStatus, ...] = ()
    employment_types: tuple[EmploymentType, ...] = ()
    max_experience_years: float | None = Field(default=None, ge=0)
    watchlist: str | None = None
    posted_within_days: int | None = Field(default=None, ge=1, le=365)
    selection: SelectionPolicy = SelectionPolicy()
    schedule: str | None = Field(default=None, description="cron expression; used from Phase 12")

    @field_validator("name")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not _SLUG.fullmatch(v):
            raise ValueError(f"search profile name {v!r} must be a lowercase slug")
        return v
