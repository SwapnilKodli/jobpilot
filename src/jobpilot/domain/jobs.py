"""Canonical in-memory job representation produced by sources, before persistence."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobpilot.domain.clock import ensure_utc
from jobpilot.domain.enums import EmploymentType, RemoteStatus, SalaryPeriod


class Salary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_amount: float | None = Field(default=None, ge=0)
    max_amount: float | None = Field(default=None, ge=0)
    currency: str = Field(min_length=3, max_length=3)
    period: SalaryPeriod = SalaryPeriod.YEAR

    @field_validator("currency")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.min_amount is None and self.max_amount is None:
            raise ValueError("salary needs at least one of min_amount/max_amount")
        if (
            self.min_amount is not None
            and self.max_amount is not None
            and self.min_amount > self.max_amount
        ):
            raise ValueError("salary min_amount > max_amount")
        return self

    def annualized(self) -> tuple[float | None, float | None]:
        factor = {SalaryPeriod.YEAR: 1.0, SalaryPeriod.MONTH: 12.0, SalaryPeriod.HOUR: 2080.0}[
            self.period
        ]
        lo = self.min_amount * factor if self.min_amount is not None else None
        hi = self.max_amount * factor if self.max_amount is not None else None
        return lo, hi


class JobDraft(BaseModel):
    """A listing normalized by its source. Validation here is the VALIDATE stage's floor:
    anything that fails to construct is an invalid listing."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    source: str = Field(min_length=1, max_length=64)
    source_job_id: str = Field(min_length=1, max_length=256)
    company: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=512)
    job_url: str = Field(min_length=1)
    location: str | None = None
    remote_status: RemoteStatus = RemoteStatus.UNKNOWN
    employment_type: EmploymentType = EmploymentType.UNKNOWN
    experience_min_years: float | None = Field(default=None, ge=0, le=50)
    experience_max_years: float | None = Field(default=None, ge=0, le=50)
    experience_text: str | None = None
    salary: Salary | None = None
    application_url: str | None = None
    company_url: str | None = None
    description: str | None = None
    skills: tuple[str, ...] = ()
    qualifications: tuple[str, ...] = ()
    graduation_years: tuple[int, ...] = ()
    requisition_id: str | None = None
    posted_at: datetime | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("job_url", "application_url", "company_url")
    @classmethod
    def _http_url(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not v.lower().startswith(("http://", "https://")):
            raise ValueError("URL must be http(s)")
        return v

    @field_validator("posted_at")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        return ensure_utc(v) if v is not None else None

    @model_validator(mode="after")
    def _experience_range(self) -> Self:
        lo, hi = self.experience_min_years, self.experience_max_years
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("experience_min_years > experience_max_years")
        return self

    def content_hash(self) -> str:
        """Hash of the fields a human would consider "the posting changed"."""
        material = {
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "description": self.description,
            "employment_type": self.employment_type.value,
            "salary": self.salary.model_dump(mode="json") if self.salary else None,
            "experience": [self.experience_min_years, self.experience_max_years],
            "application_url": self.application_url,
        }
        blob = json.dumps(material, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()
