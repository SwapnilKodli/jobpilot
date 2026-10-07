"""Who to contact. People come only from sources that say where they came from.

V0 source: data/outreach/people.yaml, which you maintain (e.g. from a company's team page,
an announcement, or a contact the person published). Email addresses are never guessed
from name patterns and never "verified" by probing mail servers: a person without a
sourced address can be researched, but not emailed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobpilot.config.loader import read_yaml
from jobpilot.pipeline.normalize import fold, normalize_company_name

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class PersonIn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    full_name: str = Field(min_length=2)
    role: str = Field(min_length=2)
    source_url: str  # where you learned this person holds this role
    email: str | None = None
    email_source_url: str | None = None  # where this exact address is published
    profile_url: str | None = None

    @field_validator("source_url", "email_source_url", "profile_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is not None and not v.lower().startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return v

    @model_validator(mode="after")
    def _email_needs_source(self) -> Self:
        if self.email is not None:
            if not _EMAIL.fullmatch(self.email):
                raise ValueError(f"invalid email {self.email!r}")
            if not self.email_source_url:
                raise ValueError(
                    f"{self.full_name}: an email needs email_source_url (where it is published); "
                    "JobPilot never guesses addresses"
                )
        return self

    @property
    def first_name(self) -> str:
        return self.full_name.split()[0]


class PeopleSource(Protocol):
    def people_for(self, company: str) -> list[PersonIn]: ...


class ManualPeopleSource:
    """data/outreach/people.yaml:  companies: [{name, people: [PersonIn, ...]}]"""

    def __init__(self, path: Path) -> None:
        data = read_yaml(path, required=False)
        self._by_company: dict[str, list[PersonIn]] = {}
        for entry in data.get("companies", []) or []:
            key = normalize_company_name(str(entry["name"]))
            people = [PersonIn.model_validate(p) for p in entry.get("people", []) or []]
            self._by_company.setdefault(key, []).extend(people)

    def people_for(self, company: str) -> list[PersonIn]:
        return list(self._by_company.get(normalize_company_name(company), []))


def role_rank(role: str, priority: Sequence[str]) -> int:
    """Lower is better; roles matching nothing in the priority list rank last."""
    r = f" {fold(role)} "
    for i, key in enumerate(priority):
        if f" {key} " in r or r.strip().startswith(key):
            return i
    return len(priority)


def choose_person(people: Sequence[PersonIn], priority: Sequence[str]) -> PersonIn | None:
    """The single most relevant person; emailable people first, then by role priority.
    Never several: one well-chosen contact per company."""
    if not people:
        return None
    return sorted(
        people,
        key=lambda p: (p.email is None, role_rank(p.role, priority), p.full_name),
    )[0]
