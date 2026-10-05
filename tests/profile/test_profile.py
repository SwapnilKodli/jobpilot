from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from jobpilot.domain.errors import ConfigError
from jobpilot.profile.loader import (
    completeness_report,
    load_profile,
    load_resume_index,
    resolve_resumes,
)
from jobpilot.profile.models import CandidateProfile, ResumeIndex

ROOT = Path(__file__).resolve().parents[2]

# Fictional candidate used only in tests.
SAMPLE: dict[str, Any] = {
    "identity": {"full_name": "Test Person", "email": "test@example.com", "location": "Bengaluru"},
    "education": [
        {
            "id": "edu1",
            "institution": "Example Institute",
            "degree": "B.Tech",
            "field_of_study": "Computer Science",
            "start": "2023-08",
            "graduation": "2027-05",
            "graduation_is_expected": True,
        }
    ],
    "experience": [
        {
            "id": "exp1",
            "organization": "Example Labs",
            "role": "Software Intern",
            "kind": "internship",
            "start": "2025-05",
            "end": "2025-07",
            "bullets": [{"id": "exp1.b1", "text": "Built an internal tool", "skills": ["Python"]}],
        }
    ],
    "skills": {"languages": ["Python", "SQL"]},
    "preferences": {
        "roles": ["software_engineer"],
        "employment_types": ["INTERNSHIP"],
        "locations": ["Bengaluru"],
        "remote": ["HYBRID"],
    },
    "work_authorization": {"authorized_countries": ["IN"], "needs_sponsorship": False},
}


def test_example_template_is_valid_and_empty() -> None:
    loaded = load_profile(ROOT / "config" / "examples" / "profile.example.yaml")
    profile = loaded.profile
    assert profile.identity.full_name is None
    assert profile.education == ()
    assert profile.skills.all() == ()
    # The template is entirely gaps — the report lists them instead of filling them.
    report = completeness_report(profile)
    assert "identity.full_name" in report
    assert "education" in report
    assert "skills" in report


def test_empty_profile_has_no_invented_facts() -> None:
    profile = CandidateProfile()
    assert profile.graduation_year() is None
    assert profile.full_time_experience_years(date(2026, 10, 1)) == 0
    assert profile.fact_index() == {}
    assert profile.work_authorization.needs_sponsorship is None


def test_sample_profile_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(SAMPLE), encoding="utf-8")
    loaded = load_profile(path)
    assert loaded.profile.graduation_year() == 2027
    assert completeness_report(loaded.profile) == []
    assert loaded.profile.fact_index()["exp1.b1"] == "Built an internal tool"
    assert "python" in [s.lower() for s in loaded.profile.all_skills()]
    # Same content -> same hash; any edit -> new hash (new snapshot).
    assert load_profile(path).content_hash == loaded.content_hash
    edited = {**SAMPLE, "skills": {"languages": ["Python"]}}
    path.write_text(yaml.safe_dump(edited), encoding="utf-8")
    assert load_profile(path).content_hash != loaded.content_hash


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["experience"][0]["bullets"].append({"id": "edu1", "text": "dup id"}),
        lambda d: d["experience"][0].update(start="2025-09", end="2025-01"),
        lambda d: d["education"][0].update(graduation="May 2027"),
        lambda d: d["experience"][0].update(kind="volunteer"),
        lambda d: d["identity"].update(email="not-an-email"),
        lambda d: d.update(hobbies=["chess"]),  # unknown top-level key
        lambda d: d["experience"][0]["bullets"].append({"id": "Bad ID", "text": "x"}),
    ],
)
def test_invalid_profiles_are_rejected(mutate: Any) -> None:
    import copy

    data = copy.deepcopy(SAMPLE)
    mutate(data)
    with pytest.raises(ValidationError):
        CandidateProfile.model_validate(data)


def test_full_time_years_only_counts_stated_full_time() -> None:
    data = {
        "experience": [
            {
                "id": "a",
                "organization": "X",
                "role": "SWE",
                "kind": "full_time",
                "start": "2024-01",
                "end": "2025-07",
            },
            {
                "id": "b",
                "organization": "Y",
                "role": "Intern",
                "kind": "internship",
                "start": "2023-01",
                "end": "2023-12",
            },
            {
                "id": "c",
                "organization": "Z",
                "role": "SWE",
                "kind": "full_time",
            },  # no dates: ignored
        ]
    }
    profile = CandidateProfile.model_validate(data)
    assert profile.full_time_experience_years(date(2026, 1, 1)) == 1.5


def test_missing_profile_file_is_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_profile(tmp_path / "profile.yaml")


def test_resume_index(tmp_path: Path) -> None:
    (tmp_path / "swe.pdf").write_bytes(b"%PDF-fake")
    index = ResumeIndex.model_validate(
        {
            "variants": [
                {"key": "swe", "label": "SWE", "file": "swe.pdf"},
                {"key": "gen", "label": "General", "file": "missing.pdf"},
            ]
        }
    )
    resolved = {r.variant.key: r for r in resolve_resumes(index, tmp_path)}
    assert resolved["swe"].sha256 is not None
    assert resolved["gen"].sha256 is None
    with pytest.raises(ValidationError, match="duplicate"):
        ResumeIndex.model_validate(
            {
                "variants": [
                    {"key": "a", "label": "A", "file": "a.pdf"},
                    {"key": "a", "label": "B", "file": "b.pdf"},
                ]
            }
        )


def test_resume_paths_cannot_escape(tmp_path: Path) -> None:
    index = ResumeIndex.model_validate(
        {"variants": [{"key": "x", "label": "X", "file": "../../secret.pdf"}]}
    )
    with pytest.raises(ValueError, match="outside"):
        resolve_resumes(index, tmp_path)


def test_missing_resume_index_is_empty(tmp_path: Path) -> None:
    assert load_resume_index(tmp_path / "resumes.yaml").variants == ()
    template = load_resume_index(ROOT / "config" / "examples" / "resumes.example.yaml")
    assert template.variants == ()


def test_graduation_year_without_inventing_a_month() -> None:
    profile = CandidateProfile.model_validate({"education": [{"id": "e", "graduation_year": 2027}]})
    assert profile.graduation_year() == 2027
    assert profile.education[0].institution is None  # not required, not guessed
    assert profile.fact_index()["e"] == "2027"
    assert "education[].graduation or graduation_year" not in completeness_report(profile)
    with pytest.raises(ValidationError, match="disagrees"):
        CandidateProfile.model_validate(
            {"education": [{"id": "e", "graduation": "2026-05", "graduation_year": 2027}]}
        )


def test_achievements_are_citable_facts() -> None:
    profile = CandidateProfile.model_validate(
        {
            "achievements": [
                {"id": "ach.chess", "title": "FIDE-rated chess player", "detail": "1444"}
            ]
        }
    )
    assert profile.fact_index()["ach.chess"] == "FIDE-rated chess player (1444)"
