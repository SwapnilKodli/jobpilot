"""Candidate profile schema — the source of truth for every fact JobPilot may state about you.

Design rules:
* Nothing has a factual default. Unknown is ``None`` or an empty list, never a guess.
* Every statement that could appear in application material (experience bullets,
  project bullets, ...) carries a stable ``id`` so generated text can cite it and a
  deterministic guard can check the citation.
* ``extra="forbid"`` everywhere: a typo in ``profile.yaml`` is an error, not a silent drop.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from jobpilot.domain.enums import EmploymentType, RemoteStatus

_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_YEAR_MONTH = re.compile(r"^(19|20)\d{2}-(0[1-9]|1[0-2])$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _year_month(v: str) -> str:
    if not _YEAR_MONTH.fullmatch(v):
        raise ValueError(f"expected YYYY-MM, got {v!r}")
    return v


def _fact_id(v: str) -> str:
    if not _ID.fullmatch(v):
        raise ValueError(f"invalid id {v!r}: lowercase letters, digits, '.', '_' and '-'")
    return v


YearMonth = Annotated[str, AfterValidator(_year_month)]
FactId = Annotated[str, AfterValidator(_fact_id)]
NonEmpty = Annotated[str, Field(min_length=1)]


def year_month_to_date(value: str) -> date:
    year, month = value.split("-")
    return date(int(year), int(month), 1)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Bullet(_Model):
    id: FactId
    text: NonEmpty
    skills: tuple[str, ...] = ()


class _Dated(_Model):
    start: YearMonth | None = None
    end: YearMonth | None = Field(default=None, description="None means ongoing")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start and self.end and self.end < self.start:
            raise ValueError(f"end {self.end} is before start {self.start}")
        return self


class Links(_Model):
    linkedin: HttpUrl | None = None
    github: HttpUrl | None = None
    portfolio: HttpUrl | None = None
    other: dict[str, HttpUrl] = Field(default_factory=dict)


class Identity(_Model):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    links: Links = Links()

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v is not None and not _EMAIL.fullmatch(v):
            raise ValueError("email looks invalid")
        return v


class Education(_Dated):
    """Partial entries are fine: state what you know, leave the rest empty.

    ``graduation_year`` exists so a year can be recorded without inventing a month;
    if ``graduation`` (YYYY-MM) is also given, the two must agree.
    """

    id: FactId
    institution: str | None = None
    degree: str | None = None
    field_of_study: str | None = None
    graduation: YearMonth | None = None
    graduation_year: int | None = Field(default=None, ge=1950, le=2100)
    graduation_is_expected: bool | None = None
    grade: str | None = Field(default=None, description="GPA/CGPA/percentage exactly as stated")
    coursework: tuple[str, ...] = ()
    bullets: tuple[Bullet, ...] = ()

    @model_validator(mode="after")
    def _graduation_consistent(self) -> Self:
        if (
            self.graduation
            and self.graduation_year
            and int(self.graduation[:4]) != self.graduation_year
        ):
            raise ValueError(
                f"graduation {self.graduation} disagrees with "
                f"graduation_year {self.graduation_year}"
            )
        return self

    @property
    def stated_graduation_year(self) -> int | None:
        if self.graduation:
            return int(self.graduation[:4])
        return self.graduation_year


class Experience(_Dated):
    id: FactId
    organization: NonEmpty
    role: NonEmpty
    kind: Literal["internship", "full_time", "part_time", "contract", "freelance", "research"]
    location: str | None = None
    bullets: tuple[Bullet, ...] = ()


class Project(_Dated):
    id: FactId
    name: NonEmpty
    url: HttpUrl | None = None
    skills: tuple[str, ...] = ()
    bullets: tuple[Bullet, ...] = ()


class Leadership(_Dated):
    id: FactId
    organization: NonEmpty
    role: NonEmpty
    bullets: tuple[Bullet, ...] = ()


class Achievement(_Model):
    """An award, rating or recognition, exactly as you state it."""

    id: FactId
    title: NonEmpty
    detail: str | None = None
    date: YearMonth | None = None


class Certification(_Model):
    id: FactId
    name: NonEmpty
    issuer: str | None = None
    issued: YearMonth | None = None
    url: HttpUrl | None = None


class Skills(_Model):
    """Only skills you would defend in an interview."""

    languages: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()

    def all(self) -> tuple[str, ...]:
        return (*self.languages, *self.frameworks, *self.tools, *self.domains)


class SalaryExpectation(_Model):
    currency: str = Field(min_length=3, max_length=3)
    min_annual: float | None = Field(default=None, ge=0)
    min_monthly_stipend: float | None = Field(default=None, ge=0)


class Preferences(_Model):
    roles: tuple[str, ...] = Field(default=(), description="Role keys from scoring.role_synonyms")
    employment_types: tuple[EmploymentType, ...] = ()
    locations: tuple[str, ...] = Field(default=(), description="Most preferred first")
    remote: tuple[RemoteStatus, ...] = ()
    salary: SalaryExpectation | None = None
    available_from: YearMonth | None = None
    company_tags: tuple[str, ...] = Field(default=(), description="e.g. startup, product")


class WorkAuthorization(_Model):
    authorized_countries: tuple[str, ...] = ()
    needs_sponsorship: bool | None = None


class StandardAnswer(_Model):
    id: FactId
    question: NonEmpty
    answer: NonEmpty


class CandidateProfile(_Model):
    schema_version: Literal[1] = 1
    identity: Identity = Identity()
    education: tuple[Education, ...] = ()
    experience: tuple[Experience, ...] = ()
    projects: tuple[Project, ...] = ()
    leadership: tuple[Leadership, ...] = ()
    certifications: tuple[Certification, ...] = ()
    achievements: tuple[Achievement, ...] = ()
    skills: Skills = Skills()
    preferences: Preferences = Preferences()
    work_authorization: WorkAuthorization = WorkAuthorization()
    standard_answers: tuple[StandardAnswer, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        seen: set[str] = set()
        for fact_id, _ in self.iter_facts():
            if fact_id in seen:
                raise ValueError(f"duplicate fact id {fact_id!r}")
            seen.add(fact_id)
        return self

    def iter_facts(self) -> Iterator[tuple[str, str]]:
        """Every citable fact as (id, text)."""
        for edu in self.education:
            grad = edu.graduation or (str(edu.graduation_year) if edu.graduation_year else None)
            parts = [edu.degree, edu.field_of_study, edu.institution, grad]
            yield edu.id, ", ".join(p for p in parts if p)
            for b in edu.bullets:
                yield b.id, b.text
        for exp in self.experience:
            yield exp.id, f"{exp.role} at {exp.organization}"
            for b in exp.bullets:
                yield b.id, b.text
        for proj in self.projects:
            yield proj.id, proj.name
            for b in proj.bullets:
                yield b.id, b.text
        for lead in self.leadership:
            yield lead.id, f"{lead.role} at {lead.organization}"
            for b in lead.bullets:
                yield b.id, b.text
        for ach in self.achievements:
            yield ach.id, f"{ach.title} ({ach.detail})" if ach.detail else ach.title
        for cert in self.certifications:
            yield cert.id, cert.name
        for ans in self.standard_answers:
            yield ans.id, ans.answer

    def fact_index(self) -> dict[str, str]:
        return dict(self.iter_facts())

    def graduation_year(self) -> int | None:
        """Year of the latest stated graduation, or None if none is stated."""
        years = [y for e in self.education if (y := e.stated_graduation_year) is not None]
        return max(years) if years else None

    def full_time_experience_years(self, as_of: date) -> float:
        """Sum of stated full-time experience. Entries without a start date are ignored
        (not guessed); an entry without an end date counts up to `as_of`."""
        total_months = 0
        for exp in self.experience:
            if exp.kind != "full_time" or not exp.start:
                continue
            start = year_month_to_date(exp.start)
            end = year_month_to_date(exp.end) if exp.end else as_of
            total_months += max(0, (end.year - start.year) * 12 + (end.month - start.month))
        return round(total_months / 12, 2)

    def all_skills(self) -> tuple[str, ...]:
        """Declared skills plus skills tagged on bullets/projects (all user-provided)."""
        out: list[str] = list(self.skills.all())
        for proj in self.projects:
            out.extend(proj.skills)
        for section in (self.experience, self.projects, self.education, self.leadership):
            for item in section:
                for b in item.bullets:
                    out.extend(b.skills)
        return tuple(out)


class ResumeVariant(_Model):
    """A resume file (source document) and what it emphasises.

    The file is never treated as the canonical profile; ``profile.yaml`` is.
    """

    key: FactId
    label: NonEmpty
    file: Path
    tags: tuple[str, ...] = ()
    target_roles: tuple[str, ...] = ()


class ResumeIndex(_Model):
    variants: tuple[ResumeVariant, ...] = ()

    @model_validator(mode="after")
    def _unique_keys(self) -> Self:
        keys = [v.key for v in self.variants]
        dupes = {k for k in keys if keys.count(k) > 1}
        if dupes:
            raise ValueError(f"duplicate resume variant keys: {sorted(dupes)}")
        return self
