from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from jobpilot.domain.enums import SalaryPeriod
from jobpilot.domain.jobs import JobDraft, Salary
from tests.factories import make_draft


def test_minimal_draft_is_valid() -> None:
    draft = make_draft()
    assert draft.title == "Software Engineer"
    assert draft.employment_type.value == "UNKNOWN"


@pytest.mark.parametrize(
    "override",
    [
        {"title": "  "},
        {"company": ""},
        {"job_url": "javascript:alert(1)"},
        {"experience_min_years": 5, "experience_max_years": 2},
        {"posted_at": datetime(2026, 1, 1)},  # naive
        {"unexpected_field": 1},
    ],
)
def test_invalid_drafts_are_rejected(override: dict[str, object]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        make_draft(**override)


def test_salary_validation_and_annualization() -> None:
    with pytest.raises(ValidationError):
        Salary(currency="INR")
    with pytest.raises(ValidationError):
        Salary(min_amount=10, max_amount=5, currency="INR")
    monthly = Salary(
        min_amount=50_000, max_amount=60_000, currency="inr", period=SalaryPeriod.MONTH
    )
    assert monthly.currency == "INR"
    assert monthly.annualized() == (600_000, 720_000)


def test_content_hash_tracks_material_changes() -> None:
    a = make_draft()
    assert a.content_hash() == make_draft().content_hash()
    assert a.content_hash() != make_draft(description="changed").content_hash()
    # source metadata is not "the posting"
    assert a.content_hash() == make_draft(source_metadata={"x": 1}).content_hash()


def test_drafts_are_immutable() -> None:
    draft = make_draft()
    with pytest.raises(ValidationError):
        draft.title = "Other"  # type: ignore[misc]


def test_jobdraft_has_no_credential_fields() -> None:
    import re

    assert not [f for f in JobDraft.model_fields if re.search(r"secret|token|password|key", f)]
