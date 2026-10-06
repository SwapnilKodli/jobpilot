from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from jobpilot.config.models import SearchProfileConfig
from jobpilot.domain.enums import EmploymentType, RemoteStatus, SalaryPeriod
from jobpilot.domain.jobs import Salary
from jobpilot.profile.models import CandidateProfile, Preferences
from jobpilot.scoring.config import FactorWeights, ScoringConfig
from jobpilot.scoring.engine import ScoringEngine
from jobpilot.scoring.factors import FACTORS
from jobpilot.scoring.models import CandidateFacts, ReasonTag, ScoringJob, SearchCriteria

NOW = datetime(2026, 10, 5, 12, tzinfo=UTC)

CONFIG = ScoringConfig.model_validate(
    {
        "skill_aliases": {"js": "javascript", "postgres": "postgresql"},
        "role_synonyms": {
            "software_engineer": ["software engineer", "software developer"],
            "product_engineer": ["product engineer"],
        },
    }
)
CANDIDATE = CandidateFacts(
    skills=frozenset({"python", "sql", "javascript", "react"}),
    experience_years=0.0,
    graduation_year=2027,
    salary_currency="INR",
    min_monthly_stipend=30_000,
    min_annual_salary=1_200_000,
    preferred_company_tags=frozenset({"startup"}),
)
CRITERIA = SearchCriteria(
    roles=("product_engineer", "software_engineer"),
    exclude_keywords=("senior", "staff"),
    locations=("bengaluru", "hyderabad"),
    remote=(RemoteStatus.REMOTE, RemoteStatus.HYBRID),
    employment_types=(EmploymentType.INTERNSHIP, EmploymentType.NEW_GRAD),
    max_experience_years=1,
)


def job(**overrides: Any) -> ScoringJob:
    data: dict[str, Any] = {
        "title": "Product Engineer",
        "skills": ("Python", "SQL", "JS", "Postgres"),
        "employment_type": EmploymentType.NEW_GRAD,
        "experience_min_years": 0,
        "location": "Bangalore, India",
        "remote_status": RemoteStatus.HYBRID,
        "posted_at": NOW - timedelta(days=2),
        "graduation_years": (2026, 2027),
        "company_tier": 4,
        "company_tags": ("startup", "product"),
    }
    data.update(overrides)
    return ScoringJob.model_validate(data)


def score(**overrides: Any) -> Any:
    return ScoringEngine(CONFIG).score(job(**overrides), CANDIDATE, CRITERIA, NOW)


def test_strong_match_golden() -> None:
    result = score()
    assert not result.blocked
    # 20 role + 18.75 skills + 15 exp + 10 type + 10 loc + 5 mode + 5 edu
    # + 1.5 salary (unknown -> neutral) + 4 company + 3 recency = 92.25
    assert {r.factor: r.points for r in result.reasons} == {
        "role_fit": 20, "skill_match": 18.75, "experience": 15, "employment_type": 10,
        "location": 10, "work_mode": 5, "education": 5, "salary": 1.5, "company": 4,
        "recency": 3,
    }  # fmt: skip
    assert result.score == 92
    sm = result.reason("skill_match")
    assert sm.tag == ReasonTag.MATCH
    assert sm.points == 18.75 and sm.max_points == 25
    assert sm.data == {
        "matched": ["python", "sql", "javascript"],
        "missing": ["postgresql"],
        "coverage": 0.75,
        "extracted": False,
    }
    assert result.reason("role_fit").tag == ReasonTag.MATCH
    assert "#1 location preference" in result.reason("location").explanation


def test_output_is_machine_readable() -> None:
    dumped = json.loads(score().model_dump_json())
    assert set(dumped) == {"score", "blocked", "blockers", "reasons", "config_hash"}
    first = dumped["reasons"][0]
    assert set(first) == {"factor", "points", "max_points", "tag", "explanation", "data"}
    assert [r["factor"] for r in dumped["reasons"]] == list(FACTORS)


def test_deterministic() -> None:
    assert score().model_dump_json() == score().model_dump_json()


def test_points_sum_to_score() -> None:
    result = score(title="Data Analyst", location="Mumbai", posted_at=NOW - timedelta(days=20))
    total = sum(r.points for r in result.reasons)
    possible = sum(r.max_points for r in result.reasons)
    assert result.score == round(100 * total / possible)
    assert possible == 100


def test_missing_data_is_neutral_not_penalised() -> None:
    sparse = ScoringJob(title="Product Engineer")
    result = ScoringEngine(CONFIG).score(sparse, CANDIDATE, CRITERIA, NOW)
    unknown = [r for r in result.reasons if r.tag == ReasonTag.UNKNOWN]
    assert {r.factor for r in unknown} == {
        "skill_match", "experience", "employment_type", "location", "work_mode",
        "education", "salary", "company", "recency",
    }  # fmt: skip
    assert all(r.points == r.max_points * CONFIG.neutral_fraction for r in unknown)
    assert not result.blocked


@pytest.mark.parametrize(
    ("overrides", "factor", "tag"),
    [
        ({"title": "Accountant"}, "role_fit", ReasonTag.MISMATCH),
        (
            {"title": "Engineer", "description": "Join as a product engineer"},
            "role_fit",
            ReasonTag.PARTIAL,
        ),
        ({"skills": ("Go", "Rust")}, "skill_match", ReasonTag.MISMATCH),
        ({"skills": ("Python", "Go")}, "skill_match", ReasonTag.PARTIAL),
        ({"experience_min_years": 2}, "experience", ReasonTag.PARTIAL),
        ({"experience_min_years": 5}, "experience", ReasonTag.MISMATCH),
        ({"employment_type": EmploymentType.CONTRACT}, "employment_type", ReasonTag.MISMATCH),
        ({"employment_type": EmploymentType.FULL_TIME}, "employment_type", ReasonTag.PARTIAL),
        ({"location": "Hyderabad"}, "location", ReasonTag.PREFERENCE),
        ({"location": "Pune"}, "location", ReasonTag.MISMATCH),
        (
            {"location": "Remote", "remote_status": RemoteStatus.REMOTE},
            "location",
            ReasonTag.PREFERENCE,
        ),
        ({"remote_status": RemoteStatus.ONSITE}, "work_mode", ReasonTag.MISMATCH),
        ({"graduation_years": (2025,)}, "education", ReasonTag.MISMATCH),
        ({"posted_at": NOW - timedelta(days=90)}, "recency", ReasonTag.MISMATCH),
        ({"posted_at": NOW - timedelta(days=20)}, "recency", ReasonTag.PARTIAL),
        ({"company_tier": 2, "company_tags": ()}, "company", ReasonTag.PARTIAL),
    ],
)
def test_factor_tags(overrides: dict[str, Any], factor: str, tag: ReasonTag) -> None:
    assert score(**overrides).reason(factor).tag == tag


def test_location_rank_decays() -> None:
    first = score(location="Bengaluru").reason("location")
    second = score(location="Hyderabad").reason("location")
    assert first.points > second.points > 0
    assert second.data == {"match": "hyderabad", "rank": 2}


def test_salary_internship_uses_monthly_stipend() -> None:
    ok = score(
        employment_type=EmploymentType.INTERNSHIP,
        salary=Salary(max_amount=40_000, currency="INR", period=SalaryPeriod.MONTH),
    ).reason("salary")
    low = score(
        employment_type=EmploymentType.INTERNSHIP,
        salary=Salary(max_amount=15_000, currency="INR", period=SalaryPeriod.MONTH),
    ).reason("salary")
    foreign = score(salary=Salary(max_amount=100_000, currency="USD")).reason("salary")
    assert ok.tag == ReasonTag.MATCH
    assert low.tag == ReasonTag.MISMATCH
    assert foreign.tag == ReasonTag.UNKNOWN


@pytest.mark.parametrize(
    ("overrides", "rule"),
    [
        ({"experience_min_years": 3}, "experience_gap"),
        ({"experience_min_years": 1.5}, "search_max_experience"),
        ({"employment_type": EmploymentType.CONTRACT}, "employment_type"),
        ({"title": "Senior Product Engineer"}, "excluded_keyword"),
    ],
)
def test_blockers(overrides: dict[str, Any], rule: str) -> None:
    result = score(**overrides)
    assert result.blocked
    assert rule in {b.rule for b in result.blockers}
    assert not result.is_high_fit(0)


def test_blockers_do_not_change_the_number() -> None:
    cfg_no_blockers = CONFIG.model_copy(
        update={"blockers": CONFIG.blockers.model_copy(update={"excluded_title_keywords": False})}
    )
    blocked = score(title="Senior Product Engineer")
    unblocked = ScoringEngine(cfg_no_blockers).score(
        job(title="Senior Product Engineer"), CANDIDATE, CRITERIA, NOW
    )
    assert blocked.blocked and not unblocked.blocked
    assert blocked.score == unblocked.score


def test_weights_are_configurable() -> None:
    skills_only = CONFIG.model_copy(
        update={
            "weights": FactorWeights(
                **dict.fromkeys(FactorWeights.model_fields, 0) | {"skill_match": 10}
            )
        }
    )
    result = ScoringEngine(skills_only).score(job(), CANDIDATE, CRITERIA, NOW)
    assert [r.factor for r in result.reasons] == ["skill_match"]
    assert result.score == 75
    assert result.config_hash != score().config_hash


def test_factor_registry_matches_weights() -> None:
    assert set(FACTORS) == set(FactorWeights.model_fields)


def test_criteria_fall_back_to_profile_preferences() -> None:
    prefs = Preferences(
        roles=("software_engineer",),
        locations=("Bangalore", "Pune"),
        employment_types=(EmploymentType.INTERNSHIP,),
    )
    criteria = SearchCriteria.build(None, prefs)
    assert criteria.locations == ("bengaluru", "pune")
    assert criteria.roles == ("software_engineer",)
    sp = SearchProfileConfig(name="x", locations=("Hyderabad",), keywords={"exclude": ["Senior"]})
    merged = SearchCriteria.build(sp, prefs)
    assert merged.locations == ("hyderabad",)
    assert merged.roles == ("software_engineer",)  # not set in the search profile
    assert merged.exclude_keywords == ("senior",)


def test_candidate_facts_come_only_from_profile() -> None:
    facts = CandidateFacts.from_profile(CandidateProfile(), NOW.date())
    assert facts.skills == frozenset()
    assert facts.graduation_year is None
    assert facts.salary_currency is None
    assert facts.experience_years == 0


# ------------------------------------------------- realistic-shot targeting (Phase 4)

TARGET = SearchCriteria.build(
    SearchProfileConfig(
        name="t",
        locations=("Bengaluru", "India", "Remote"),
        roles=("software_engineer",),
        employment_types=(EmploymentType.INTERNSHIP, EmploymentType.NEW_GRAD),
    ),
    None,
)


def loc(location: str | None, remote: RemoteStatus = RemoteStatus.UNKNOWN) -> Any:
    j = job(location=location, remote_status=remote)
    return ScoringEngine(CONFIG).score(j, CANDIDATE, TARGET, NOW).reason("location")


def test_location_preferences_accept_country_and_remote() -> None:
    assert TARGET.locations == ("bengaluru", "country:in", "remote")
    blr = loc("Bangalore")
    pune = loc("Pune, Maharashtra")
    remote = loc("Remote", RemoteStatus.REMOTE)
    london = loc("London, UK")
    assert (blr.data["rank"], pune.data["rank"], remote.data["rank"]) == (1, 2, 3)
    assert blr.points > pune.points > remote.points > 0
    assert "India (Pune)" in pune.explanation
    assert london.tag == ReasonTag.MISMATCH
    assert loc(None).tag == ReasonTag.UNKNOWN


def test_india_only_text_matches_country() -> None:
    assert loc("Anywhere in India").data["match"] == "country:in"


def test_seniority_blocker() -> None:
    blockers = CONFIG.blockers.model_copy(update={"disallowed_title_levels": ("senior", "l3")})
    cfg = CONFIG.model_copy(update={"blockers": blockers})
    for title, blocked in [
        ("Senior Software Engineer", True),
        ("Software Engineer III", True),
        ("Software Engineer II", False),
        ("Software Engineer Intern", False),
    ]:
        result = ScoringEngine(cfg).score(job(title=title), CANDIDATE, SearchCriteria(), NOW)
        assert ("seniority" in {b.rule for b in result.blockers}) is blocked, title


def test_extracted_skills_are_labelled() -> None:
    r = score(skills_extracted=True).reason("skill_match")
    assert "found in the description" in r.explanation
    assert r.data["extracted"] is True


def test_repository_scoring_config_is_valid() -> None:
    from pathlib import Path

    from jobpilot.config.loader import load_scoring

    cfg = load_scoring(Path(__file__).resolve().parents[2] / "config" / "scoring.yaml")
    assert set(cfg.weights.model_dump()) == set(FACTORS)
    assert "senior" in cfg.blockers.disallowed_title_levels
    targets = {"ml_engineer", "data_engineer", "data_scientist", "forward_deployed_engineer"}
    assert targets <= set(cfg.role_synonyms)


def test_empty_candidate_skills_are_unknown_not_mismatch() -> None:
    no_skills = CANDIDATE.model_copy(update={"skills": frozenset()})
    reason = ScoringEngine(CONFIG).score(job(), no_skills, CRITERIA, NOW).reason("skill_match")
    assert reason.tag == ReasonTag.UNKNOWN
    assert reason.points == reason.max_points * CONFIG.neutral_fraction
    assert "profile lists no skills" in reason.explanation


def test_candidate_skills_include_vocabulary_terms_inside_own_phrases() -> None:
    profile = CandidateProfile.model_validate(
        {
            "skills": {
                "domains": ["LLM orchestration", "RAG"],
                "tools": ["PostgreSQL", "Next.js"],
                "provenance": {"source": "resume", "status": "verified"},
            }
        }
    )
    facts = CandidateFacts.from_profile(
        profile, NOW.date(), {"next.js": "nextjs"}, ("llm", "rag", "sql", "nextjs", "python")
    )
    assert {"llm", "rag", "nextjs", "llm orchestration", "postgresql"} <= facts.skills
    assert "sql" not in facts.skills  # no cross-term implication
    assert "python" not in facts.skills  # nothing that wasn't stated


def test_scoring_ignores_unverified_skills() -> None:
    profile = CandidateProfile.model_validate(
        {
            "skills": {
                "languages": [
                    "Python",
                    {"name": "Go", "provenance": {"source": "portfolio"}},  # unconfirmed
                ],
                "provenance": {"source": "resume", "status": "verified"},
            }
        }
    )
    facts = CandidateFacts.from_profile(profile, NOW.date())
    assert facts.skills == frozenset({"python"})
    # without any provenance, nothing counts (fail-closed)
    bare = CandidateProfile.model_validate({"skills": {"languages": ["Python"]}})
    assert CandidateFacts.from_profile(bare, NOW.date()).skills == frozenset()


@pytest.mark.parametrize(
    ("location", "remote", "tag", "blocked"),
    [
        ("Bangalore", RemoteStatus.ONSITE, ReasonTag.PREFERENCE, False),
        ("Remote", RemoteStatus.REMOTE, ReasonTag.PREFERENCE, False),
        ("Remote - APAC", RemoteStatus.REMOTE, ReasonTag.PREFERENCE, False),  # may include India
        ("Mexico", RemoteStatus.REMOTE, ReasonTag.MISMATCH, True),  # remote *for Mexico*
        ("Remote - United States", RemoteStatus.REMOTE, ReasonTag.MISMATCH, True),
        ("London / United Kingdom", RemoteStatus.REMOTE, ReasonTag.MISMATCH, True),
        ("San Francisco", RemoteStatus.HYBRID, ReasonTag.MISMATCH, True),
        ("Gandhinagar, Gujarat", RemoteStatus.ONSITE, ReasonTag.PREFERENCE, False),  # India
        (None, RemoteStatus.UNKNOWN, ReasonTag.UNKNOWN, False),  # unknown is never blocked
    ],
)
def test_location_realism(
    location: str | None, remote: RemoteStatus, tag: ReasonTag, blocked: bool
) -> None:
    cfg = CONFIG.model_copy(
        update={"blockers": CONFIG.blockers.model_copy(update={"location_mismatch": True})}
    )
    result = ScoringEngine(cfg).score(
        job(location=location, remote_status=remote), CANDIDATE, TARGET, NOW
    )
    assert result.reason("location").tag == tag
    assert ("location" in {b.rule for b in result.blockers}) is blocked
    if location == "Mexico":
        assert "restricted to Mexico" in result.reason("location").explanation


def test_location_blocker_is_opt_in() -> None:
    result = ScoringEngine(CONFIG).score(job(location="San Francisco"), CANDIDATE, TARGET, NOW)
    assert "location" not in {b.rule for b in result.blockers}


def test_group_product_manager_is_senior() -> None:
    from jobpilot.pipeline.normalize import extract_levels, normalize_title

    assert "group" in extract_levels(normalize_title("Group Product Manager (Growth)"))
    assert "group" not in extract_levels(normalize_title("Software Engineer, Payments Group"))
