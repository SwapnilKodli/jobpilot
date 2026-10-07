"""Candidate profile schema — the source of truth for every fact JobPilot may state about you.

Design rules:
* Nothing has a factual default. Unknown is ``None`` or an empty list, never a guess.
* Every statement that could appear in application material (experience bullets,
  project bullets, ...) carries a stable ``id`` so generated text can cite it and a
  deterministic guard can check the citation.
* ``extra="forbid"`` everywhere: a typo in ``profile.yaml`` is an error, not a silent drop.
* Every fact carries ``provenance`` (source + status). Without it a fact is
  ``needs_confirmation`` and cannot be cited — see ``jobpilot.profile.claims``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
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
from jobpilot.profile.provenance import UNVERIFIED, Provenance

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


class ValueClaim(_Model):
    """A specific value inside a bullet (a number, a status word) with its own
    provenance, so one disputed figure can be blocked without blocking the bullet."""

    id: FactId
    value: NonEmpty
    provenance: Provenance = UNVERIFIED


class Bullet(_Model):
    id: FactId
    text: NonEmpty
    skills: tuple[str, ...] = ()
    provenance: Provenance = UNVERIFIED
    claims: tuple[ValueClaim, ...] = ()

    @model_validator(mode="after")
    def _claims_quote_the_text(self) -> Self:
        for claim in self.claims:
            if claim.value not in self.text:
                raise ValueError(f"claim {claim.id!r}: {claim.value!r} is not in the bullet text")
        return self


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


_IDENTITY_FIELDS = frozenset(
    {"full_name", "email", "phone", "location", "linkedin", "github", "portfolio"}
)


class Identity(_Model):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    links: Links = Links()
    provenance: Provenance = UNVERIFIED
    field_provenance: dict[str, Provenance] = Field(
        default_factory=dict,
        description="Per-field overrides: full_name, email, ..., linkedin, other.<key>",
    )

    @field_validator("field_provenance")
    @classmethod
    def _known_fields(cls, v: dict[str, Provenance]) -> dict[str, Provenance]:
        for key in v:
            if key not in _IDENTITY_FIELDS and not key.startswith("other."):
                raise ValueError(f"unknown identity field {key!r}")
        return v

    def provenance_of(self, field: str) -> Provenance:
        return self.field_provenance.get(field, self.provenance)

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
    provenance: Provenance = UNVERIFIED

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
    provenance: Provenance = UNVERIFIED


class ProjectStatus(StrEnum):
    """Only what you have stated. NOT_STATED is never upgraded by JobPilot."""

    NOT_STATED = "not_stated"
    IDEA = "idea"
    IN_PROGRESS = "in_progress"
    PROTOTYPE = "prototype"
    COMPLETED = "completed"
    DEPLOYED = "deployed"


class Project(_Dated):
    id: FactId
    name: NonEmpty
    url: HttpUrl | None = None
    status: ProjectStatus = ProjectStatus.NOT_STATED
    skills: tuple[str, ...] = ()
    bullets: tuple[Bullet, ...] = ()
    provenance: Provenance = UNVERIFIED


class Leadership(_Dated):
    id: FactId
    organization: NonEmpty
    role: NonEmpty
    bullets: tuple[Bullet, ...] = ()
    provenance: Provenance = UNVERIFIED


class Achievement(_Model):
    """An award, rating or recognition, exactly as you state it."""

    id: FactId
    title: NonEmpty
    detail: str | None = None
    date: YearMonth | None = None
    provenance: Provenance = UNVERIFIED


class Certification(_Model):
    id: FactId
    name: NonEmpty
    issuer: str | None = None
    issued: YearMonth | None = None
    url: HttpUrl | None = None
    provenance: Provenance = UNVERIFIED


class SkillItem(_Model):
    """A skill with its own provenance (overrides the section default)."""

    name: NonEmpty
    provenance: Provenance = UNVERIFIED


SkillEntry = SkillItem | str


class Skills(_Model):
    """Only skills you would defend in an interview. Plain strings take the section
    ``provenance``; a ``{name, provenance}`` entry carries its own."""

    languages: tuple[SkillEntry, ...] = ()
    frameworks: tuple[SkillEntry, ...] = ()
    tools: tuple[SkillEntry, ...] = ()
    domains: tuple[SkillEntry, ...] = ()
    provenance: Provenance = UNVERIFIED

    def entries(self) -> list[tuple[str, Provenance]]:
        out: list[tuple[str, Provenance]] = []
        for entry in (*self.languages, *self.frameworks, *self.tools, *self.domains):
            if isinstance(entry, SkillItem):
                out.append((entry.name, entry.provenance))
            else:
                out.append((entry, self.provenance))
        return out

    def all(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.entries())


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
    provenance: Provenance = UNVERIFIED


class ProofPoint(_Model):
    """A short, reusable excerpt for emails and answers.

    ``text`` must appear verbatim (case/whitespace-insensitive) inside the cited fact, so a
    proof point can never say more than the fact it quotes; it is usable exactly when that
    fact is usable. ``tags`` let writers pick the most relevant proof for a job or company.
    """

    id: FactId
    fact_id: FactId
    text: NonEmpty
    tags: tuple[str, ...] = ()
    form: Literal["action", "detail"] = Field(
        default="action",
        description="action: starts with a verb ('Built …'); detail: a supporting phrase "
        "('10 bots across 7 clients') appended to an action from the same fact",
    )


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


@dataclass(frozen=True, slots=True)
class FactRecord:
    """One citable fact. ``usable`` requires this fact AND its parent to be verified."""

    id: str
    text: str
    provenance: Provenance
    parent_id: str | None = None
    parent_usable: bool = True

    @property
    def usable(self) -> bool:
        return self.provenance.usable and self.parent_usable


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
    proof_points: tuple[ProofPoint, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        seen: set[str] = set()
        for record in self.iter_fact_records():
            if record.id in seen:
                raise ValueError(f"duplicate fact id {record.id!r}")
            seen.add(record.id)
        facts = {r.id: r.text for r in self.iter_fact_records()}
        for point in self.proof_points:
            if point.id in seen:
                raise ValueError(f"duplicate fact id {point.id!r}")
            seen.add(point.id)
            source = facts.get(point.fact_id)
            if source is None:
                raise ValueError(f"proof point {point.id!r} cites unknown fact {point.fact_id!r}")
            if _squash(point.text) not in _squash(source):
                raise ValueError(
                    f"proof point {point.id!r} is not a verbatim excerpt of {point.fact_id!r}"
                )
        return self

    def usable_proof_points(self) -> list[ProofPoint]:
        usable = {r.id for r in self.iter_fact_records() if r.usable}
        return [p for p in self.proof_points if p.fact_id in usable]

    def fact_record(self, fact_id: str) -> FactRecord | None:
        return next((r for r in self.iter_fact_records() if r.id == fact_id), None)

    def iter_fact_records(self) -> Iterator[FactRecord]:
        """Every citable fact — including value claims inside bullets — with provenance."""
        for edu in self.education:
            grad = edu.graduation or (str(edu.graduation_year) if edu.graduation_year else None)
            parts = [edu.degree, edu.field_of_study, edu.institution, grad]
            yield FactRecord(edu.id, ", ".join(p for p in parts if p), edu.provenance)
            yield from _bullet_records(edu.id, edu.provenance, edu.bullets)
        for exp in self.experience:
            yield FactRecord(exp.id, f"{exp.role} at {exp.organization}", exp.provenance)
            yield from _bullet_records(exp.id, exp.provenance, exp.bullets)
        for proj in self.projects:
            yield FactRecord(proj.id, proj.name, proj.provenance)
            yield from _bullet_records(proj.id, proj.provenance, proj.bullets)
        for lead in self.leadership:
            yield FactRecord(lead.id, f"{lead.role} at {lead.organization}", lead.provenance)
            yield from _bullet_records(lead.id, lead.provenance, lead.bullets)
        for ach in self.achievements:
            text = f"{ach.title} ({ach.detail})" if ach.detail else ach.title
            yield FactRecord(ach.id, text, ach.provenance)
        for cert in self.certifications:
            yield FactRecord(cert.id, cert.name, cert.provenance)
        for ans in self.standard_answers:
            yield FactRecord(ans.id, ans.answer, ans.provenance)

    def iter_facts(self) -> Iterator[tuple[str, str]]:
        """Every citable fact as (id, text), regardless of status."""
        for record in self.iter_fact_records():
            yield record.id, record.text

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

    def all_skills(self, *, usable_only: bool = False) -> tuple[str, ...]:
        """Declared skills plus skills tagged on projects/bullets. With ``usable_only``,
        only skills whose provenance (and their parent's) is verified."""
        out: list[str] = [
            name for name, prov in self.skills.entries() if not usable_only or prov.usable
        ]
        for proj in self.projects:
            if not usable_only or proj.provenance.usable:
                out.extend(proj.skills)
        parents: list[Education | Experience | Project | Leadership] = [
            *self.experience,
            *self.projects,
            *self.education,
            *self.leadership,
        ]
        for item in parents:
            for b in item.bullets:
                if not usable_only or (item.provenance.usable and b.provenance.usable):
                    out.extend(b.skills)
        return tuple(out)


def _bullet_records(
    parent_id: str, parent: Provenance, bullets: tuple[Bullet, ...]
) -> Iterator[FactRecord]:
    for b in bullets:
        yield FactRecord(b.id, b.text, b.provenance, parent_id, parent.usable)
        bullet_ok = parent.usable and b.provenance.usable
        for claim in b.claims:
            yield FactRecord(claim.id, claim.value, claim.provenance, b.id, bullet_ok)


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
