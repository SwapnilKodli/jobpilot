from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.pipeline.enrich import enrich, experience_from_description, extract_skills
from jobpilot.pipeline.validate import Severity, is_valid, validate_draft
from tests.factories import make_draft

VOCAB = ("python", "sql", "c++", "node.js", "machine learning", "java", "javascript", "react")
NOW = datetime(2026, 10, 5, tzinfo=UTC)


def test_extract_skills_whole_words_and_aliases() -> None:
    text = "We use Python, C++ and Node.js. JavaScript (and some Java) with React."
    assert extract_skills(text, VOCAB, {"node.js": "nodejs"}) == [
        "python", "c++", "nodejs", "java", "javascript", "react",
    ]  # fmt: skip
    assert extract_skills("javascript only", VOCAB) == ["javascript"]  # no "java"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We have 10+ years of history.\nYou bring 2+ years of experience.", (2.0, None)),
        ("Experience: 0 - 2 years", (0.0, 2.0)),
        ("Founded 12 years ago. Great snacks.", (None, None)),
        ("Freshers with internship experience welcome", (0.0, 0.0)),
    ],
)
def test_experience_only_from_experience_sentences(
    text: str, expected: tuple[float | None, float | None]
) -> None:
    assert experience_from_description(text) == expected


def test_enrich_fills_only_missing_fields_and_records_them() -> None:
    draft = make_draft(
        title="Software Engineer Intern",
        location="Bengaluru (Hybrid)",
        description="Open to 2027 batch. Requires 1+ years of experience with Python and SQL.",
    )
    out = enrich(draft, skill_vocabulary=VOCAB)
    assert out.employment_type == EmploymentType.INTERNSHIP
    assert out.remote_status == RemoteStatus.HYBRID
    assert out.experience_min_years == 1.0
    assert out.graduation_years == (2027,)
    assert out.skills == ("python", "sql")
    assert out.source_metadata["enriched"] == [
        "employment_type", "experience", "graduation_years", "remote_status", "skills",
    ]  # fmt: skip


def test_enrich_never_overrides_source_values() -> None:
    draft = make_draft(
        employment_type=EmploymentType.FULL_TIME,
        experience_min_years=3,
        skills=("Go",),
        description="Intern? 0 years of experience. Python.",
    )
    out = enrich(draft, skill_vocabulary=VOCAB)
    assert out.employment_type == EmploymentType.FULL_TIME
    assert out.experience_min_years == 3
    assert out.skills == ("Go",)


def test_enrich_is_identity_when_nothing_found() -> None:
    draft = make_draft(description="We are a great team.", location="Bengaluru")
    assert enrich(draft, skill_vocabulary=VOCAB) is draft


def test_validation() -> None:
    assert is_valid(validate_draft(make_draft(description="x"), NOW))
    issues = validate_draft(make_draft(posted_at=NOW + timedelta(days=3)), NOW)
    assert not is_valid(issues)
    assert issues[0].field == "posted_at"
    assert not is_valid(validate_draft(make_draft(title="12345"), NOW))
    warnings = validate_draft(make_draft(company="Confidential", location=None), NOW)
    assert is_valid(warnings)
    assert {i.field for i in warnings if i.severity == Severity.WARNING} == {
        "company", "description", "location",
    }  # fmt: skip
