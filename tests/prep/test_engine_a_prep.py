"""Engine A: proof points, strategy decision, resume choice, application package."""

from __future__ import annotations

import copy
import dataclasses
from typing import Any

import pytest
from pydantic import ValidationError

from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.prep.package import JobContext, build_package, choose_resume
from jobpilot.prep.proof import introduction, proof_sentence, rank_proof_points
from jobpilot.prep.strategy import ResumeChoice, StrategyDecision, decide
from jobpilot.profile.claims import ViolationKind, check_claims
from jobpilot.profile.models import CandidateProfile, ResumeVariant
from jobpilot.scoring.config import ScoringConfig
from jobpilot.scoring.engine import ScoringEngine
from jobpilot.scoring.models import CandidateFacts, ScoringJob, SearchCriteria
from jobpilot.sources.base import AutomationLevel
from tests.conftest import T0
from tests.prep.conftest import PROFILE

JOB = JobContext(
    title="Forward Deployed Engineer",
    company="Northwind",
    description="Build voice agents with customers. Python and SQL.",
    skills=("python", "sql"),
    roles=("forward_deployed_engineer",),
)


# --------------------------------------------------------------------- proof points


def test_proof_points_must_quote_a_fact() -> None:
    bad = copy.deepcopy(PROFILE)
    bad["proof_points"].append({"id": "pp.x", "fact_id": "exp.voice", "text": "Led a team of 20"})
    with pytest.raises(ValidationError, match="verbatim excerpt"):
        CandidateProfile.model_validate(bad)
    bad["proof_points"][-1] = {"id": "pp.x", "fact_id": "nope", "text": "x"}
    with pytest.raises(ValidationError, match="unknown fact"):
        CandidateProfile.model_validate(bad)


def test_unverified_fact_hides_its_proof_points() -> None:
    data = copy.deepcopy(PROFILE)
    data["projects"][0]["provenance"] = {"source": "portfolio"}
    profile = CandidateProfile.model_validate(data)
    assert "pp.quant" not in {p.id for p in profile.usable_proof_points()}


def test_ranking_prefers_relevant_proof(profile: CandidateProfile) -> None:
    assert rank_proof_points(profile, ["voice agent", "llm"])[0].id == "pp.voice"
    assert rank_proof_points(profile, ["data", "systems"])[0].id == "pp.quant"


def test_introduction_and_proof_sentences(profile: CandidateProfile) -> None:
    intro = introduction(profile)
    assert intro is not None
    assert intro.text == (
        "I'm a Computer Science student at Example University (graduating 2027) "
        "and an AI Product Engineer intern at Acme Labs"
    )
    assert set(intro.fact_ids) == {"edu", "exp"}
    voice = proof_sentence(profile, profile.proof_points[0])
    assert voice.text == (
        "At Acme Labs, I built a compiler turning a plain-language brief into a deployable "
        "voice agent (10 bots across 7 clients, 268,975 calls)."
    )
    assert "pp.scale" not in {p.id for p in rank_proof_points(profile, ["scale"])}  # detail
    assert check_claims(profile, voice.fact_ids, voice.text) == []
    quant = proof_sentence(profile, profile.proof_points[3])
    assert quant.text.startswith("In Quant Platform, I built")


# ------------------------------------------------------------------------- strategy


def _score(**job: Any) -> Any:
    cfg = ScoringConfig.model_validate(
        {"role_synonyms": {"forward_deployed_engineer": ["forward deployed engineer"]}}
    )
    criteria = SearchCriteria(
        roles=("forward_deployed_engineer",),
        locations=("bengaluru",),
        employment_types=(EmploymentType.NEW_GRAD, EmploymentType.FULL_TIME),
        max_experience_years=1,
    )
    facts = CandidateFacts(skills=frozenset({"python", "sql"}), graduation_year=2027)
    base: dict[str, Any] = {
        "title": "Forward Deployed Engineer",
        "skills": ("python", "sql"),
        "location": "Bengaluru",
        "remote_status": RemoteStatus.HYBRID,
        "employment_type": EmploymentType.FULL_TIME,
        "posted_at": T0,
    }
    base.update(job)
    return ScoringEngine(cfg).score(ScoringJob.model_validate(base), facts, criteria, T0)


RESUME = ResumeChoice(key="ai", label="AI/Product", file="ai.pdf", reason="only variant")


def test_high_fit_gets_tailored_materials_and_outreach_step() -> None:
    s = decide(_score(), AutomationLevel.HUMAN_ASSISTED, min_score=60, high_fit=70,
               resume=RESUME, outreach_contact="Priya (CTO)", company="Northwind")  # fmt: skip
    assert s.decision == StrategyDecision.APPLY_WITH_TAILORED_MATERIALS
    assert any("Forward Deployed Engineer" in r for r in s.reasons)
    assert any("Priya (CTO)" in step for step in s.steps)
    assert "you submit" in s.steps[1]
    assert "Recommendation: APPLY_WITH_TAILORED_MATERIALS" in s.render()


@pytest.mark.parametrize(
    ("channel", "expected"),
    [
        (AutomationLevel.AUTOMATED, StrategyDecision.APPLY_DIRECTLY),
        (AutomationLevel.HUMAN_ASSISTED, StrategyDecision.HUMAN_ASSISTED),
        (AutomationLevel.MANUAL_ONLY, StrategyDecision.MANUAL_ONLY),
    ],
)
def test_channel_decides_ordinary_fits(
    channel: AutomationLevel, expected: StrategyDecision
) -> None:
    s = decide(_score(), channel, min_score=0, high_fit=101, resume=None)
    assert s.decision == expected


def test_blocked_or_low_is_do_not_apply() -> None:
    blocked = decide(_score(experience_min_years=5), AutomationLevel.HUMAN_ASSISTED,
                     min_score=0, high_fit=70, resume=None)  # fmt: skip
    assert blocked.decision == StrategyDecision.DO_NOT_APPLY
    assert "blocked" in blocked.steps[0]
    assert any("Requires 5" in c for c in blocked.concerns)
    low = decide(_score(), AutomationLevel.HUMAN_ASSISTED, min_score=99, high_fit=100, resume=None)
    assert low.decision == StrategyDecision.DO_NOT_APPLY


# --------------------------------------------------------------------------- resume


def test_resume_choice() -> None:
    variants = [
        ResumeVariant(key="swe", label="SWE", file="swe.pdf", target_roles=("software_engineer",)),
        ResumeVariant(key="fde", label="FDE", file="fde.pdf", target_roles=("forward_deployed_engineer",), tags=("python",)),
        ResumeVariant(key="ghost", label="Ghost", file="none.pdf", target_roles=("forward_deployed_engineer",)),
    ]  # fmt: skip
    choice = choose_resume(variants, JOB, files_present={"swe", "fde"})
    assert choice is not None and choice.key == "fde"
    assert choose_resume(variants, JOB, files_present=set()) is None


# -------------------------------------------------------------------------- package


def test_package_is_grounded_and_passes_the_guard(profile: CandidateProfile) -> None:
    strategy = decide(
        _score(), AutomationLevel.HUMAN_ASSISTED, min_score=0, high_fit=70, resume=RESUME
    )
    materials, findings = build_package(profile, JOB, strategy)
    assert findings == []
    why = materials.answers[0]
    assert "Forward Deployed Engineer role at Northwind" in why.answer
    assert "At Acme Labs, I architected an event-driven" in why.answer  # most relevant first
    assert "51 test suites" not in why.answer  # the excerpt stops before the disputed value
    assert set(why.fact_ids) >= {"edu", "exp", "exp.engine"}
    # The engine bullet contains an unconfirmed value, so the verbatim-fact answer falls
    # back to the next relevant fact instead of quoting it.
    assert materials.answers[1].answer == profile.fact_index()["exp.voice"]
    assert materials.cover_letter is None  # not asked for
    assert materials.recruiter_message and len(materials.recruiter_message) < 600
    assert materials.resume_reason and materials.resume_reason.startswith("AI/Product")
    assert materials.generator == "template:v0"


def test_cover_letter_only_when_requested(profile: CandidateProfile) -> None:
    job = dataclasses.replace(JOB, description="Please include a cover letter.")
    strategy = decide(
        _score(), AutomationLevel.HUMAN_ASSISTED, min_score=0, high_fit=70, resume=None
    )
    materials, findings = build_package(profile, job, strategy)
    assert materials.cover_letter and materials.cover_letter.startswith("Dear Northwind team")
    assert findings == []


def test_guard_catches_invented_numbers_and_blocked_values(profile: CandidateProfile) -> None:
    text = "I led a 15-person team and wrote 51 test suites."
    kinds = {v.kind for v in check_claims(profile, ["exp.engine"], text)}
    assert ViolationKind.UNSUPPORTED_NUMBER in kinds  # "15" is in no cited fact
    assert ViolationKind.BLOCKED_VALUE in kinds  # "51 test suites" is unconfirmed
    assert check_claims(profile, ["exp.voice"], "268,975 calls", other_sources=[]) == []
    assert check_claims(profile, [], "the SDE 2 role", other_sources=["SDE 2 Infra"]) == []
