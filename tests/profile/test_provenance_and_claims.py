"""Provenance on every fact, and the claim gate application material must pass."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from jobpilot.profile.claims import (
    ViolationKind,
    blocked_values,
    check_claims,
    claimable_fact_ids,
    needs_review,
)
from jobpilot.profile.models import CandidateProfile, ProjectStatus
from jobpilot.profile.provenance import FactSource, FactStatus, Provenance

V = {"source": "resume", "status": "verified"}

# Fictional data shaped like a real profile.
PROFILE: dict[str, Any] = {
    "identity": {
        "full_name": "Test Person",
        "provenance": V,
        "field_provenance": {"linkedin": {"source": "user_statement", "status": "verified"}},
    },
    "experience": [
        {
            "id": "exp1",
            "organization": "Example Labs",
            "role": "Intern",
            "kind": "internship",
            "provenance": V,
            "bullets": [
                {
                    "id": "exp1.b1",
                    "text": "Rebuilt a pipeline run by a 9-person pod, with 51 test suites.",
                    "provenance": V,
                    "claims": [
                        {
                            "id": "exp1.b1.team",
                            "value": "9-person pod",
                            "provenance": {
                                "source": "resume",
                                "status": "needs_confirmation",
                                "conflicts_with": "portfolio: 15-20 people per client",
                            },
                        },
                        {"id": "exp1.b1.tests", "value": "51 test suites", "provenance": V},
                    ],
                },
                {"id": "exp1.b2", "text": "Shipped a compiler.", "provenance": V},
            ],
        },
        {
            "id": "exp2",
            "organization": "Somewhere",
            "role": "Volunteer",
            "kind": "part_time",
            "provenance": {"source": "portfolio"},  # needs confirmation
            "bullets": [{"id": "exp2.b1", "text": "Helped out.", "provenance": V}],
        },
    ],
    "projects": [
        {
            "id": "proj.x",
            "name": "Side Project",
            "provenance": {"source": "portfolio", "status": "verified", "note": "user confirmed"},
            "bullets": [
                {
                    "id": "proj.x.b1",
                    "text": "A study platform.",
                    "provenance": {"source": "portfolio"},
                }
            ],
        }
    ],
}


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile.model_validate(PROFILE)


def test_default_provenance_is_unusable() -> None:
    p = Provenance()
    assert (p.source, p.status, p.usable) == (
        FactSource.UNKNOWN,
        FactStatus.NEEDS_CONFIRMATION,
        False,
    )
    bare = CandidateProfile.model_validate({"achievements": [{"id": "a", "title": "Something"}]})
    assert claimable_fact_ids(bare) == frozenset()


def test_conflict_cannot_be_verified() -> None:
    with pytest.raises(ValidationError, match="unresolved conflict"):
        Provenance(source=FactSource.RESUME, status=FactStatus.VERIFIED, conflicts_with="other")
    with pytest.raises(ValidationError, match="known source"):
        Provenance(status=FactStatus.VERIFIED)


def _one_bullet(bullet: dict[str, Any]) -> dict[str, Any]:
    job = {"id": "e", "organization": "O", "role": "R", "kind": "internship", "provenance": V}
    return {"experience": [{**job, "bullets": [bullet]}]}


def test_claims_must_quote_the_bullet() -> None:
    claim = {"id": "e.c", "value": "15 people"}
    bad = _one_bullet({"id": "e.b", "text": "Led a team.", "claims": [claim]})
    with pytest.raises(ValidationError, match="not in the bullet text"):
        CandidateProfile.model_validate(bad)


def test_claimable_respects_parents(profile: CandidateProfile) -> None:
    ok = claimable_fact_ids(profile)
    assert {"exp1", "exp1.b1", "exp1.b1.tests", "exp1.b2", "proj.x"} <= ok
    assert "exp1.b1.team" not in ok  # disputed value
    assert "exp2" not in ok and "exp2.b1" not in ok  # verified bullet under unverified parent
    assert "proj.x.b1" not in ok
    assert [r.id for r in needs_review(profile)] == ["exp1.b1.team", "exp2", "exp2.b1", "proj.x.b1"]


def test_check_claims_blocks_unverified_and_disputed(profile: CandidateProfile) -> None:
    assert check_claims(profile, ["exp1.b2"], "I shipped a compiler.") == []
    v = check_claims(profile, ["exp1.b1", "exp2.b1", "nope"], "I led a 9-Person  Pod.")
    kinds = {(x.kind, x.fact_id) for x in v}
    assert (ViolationKind.UNKNOWN_FACT, "nope") in kinds
    assert (ViolationKind.UNVERIFIED_FACT, "exp2.b1") in kinds
    assert (
        ViolationKind.BLOCKED_VALUE,
        "exp1.b1.team",
    ) in kinds  # even though exp1.b1 is cited fine
    blocked = next(x for x in v if x.kind == ViolationKind.BLOCKED_VALUE)
    assert "15-20 people" in blocked.detail
    parent = next(x for x in v if x.fact_id == "exp2.b1")
    assert "parent exp2" in parent.detail


def test_blocked_value_matching_normalises_symbols() -> None:
    times = chr(0xD7)  # the multiplication sign, as written on the resume
    claim = {"id": "e.c", "value": f"44{times}", "provenance": {"source": "resume"}}
    bullet = {"id": "e.b", "text": f"Corrected a 44{times} confound.", "provenance": V}
    p = CandidateProfile.model_validate(_one_bullet({**bullet, "claims": [claim]}))
    assert "44x" in blocked_values(p)
    assert check_claims(p, ["e.b"], "fixed a 44x confound")[0].kind == ViolationKind.BLOCKED_VALUE


def test_identity_field_provenance(profile: CandidateProfile) -> None:
    ident = profile.identity
    assert ident.provenance_of("full_name").source == FactSource.RESUME
    assert ident.provenance_of("linkedin").source == FactSource.USER_STATEMENT
    with pytest.raises(ValidationError, match="unknown identity field"):
        CandidateProfile.model_validate({"identity": {"field_provenance": {"shoe_size": V}}})


def test_project_status_defaults_to_not_stated(profile: CandidateProfile) -> None:
    assert profile.projects[0].status == ProjectStatus.NOT_STATED


def test_template_uses_provenance() -> None:
    from pathlib import Path

    from jobpilot.profile.loader import load_profile

    root = Path(__file__).resolve().parents[2]
    load_profile(root / "config" / "examples" / "profile.example.yaml")
    text = (root / "config" / "examples" / "profile.example.yaml").read_text(encoding="utf-8")
    assert "provenance" in text
