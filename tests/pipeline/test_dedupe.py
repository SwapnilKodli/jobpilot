"""Deduplication: merge true duplicates, never merge genuinely different openings."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from jobpilot.config.settings import DedupeSettings
from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.pipeline.dedupe import DedupeKind, JobFingerprint, decide, fingerprint
from tests.factories import make_draft


def fp(job_id: str, **overrides: Any) -> JobFingerprint:
    return replace(fingerprint(make_draft(**overrides)), job_id=job_id)


BASE = {
    "source": "greenhouse",
    "source_job_id": "1001",
    "company": "Acme",
    "title": "Software Engineer",
    "location": "Bengaluru, India",
    "job_url": "https://boards.greenhouse.io/acme/jobs/1001",
}


def other_source(**overrides: Any) -> dict[str, Any]:
    return {
        **BASE,
        "source": "adzuna",
        "source_job_id": "az-77",
        "company": "Acme Pvt. Ltd.",
        "job_url": "https://www.adzuna.in/land/ad/77",
        **overrides,
    }


# ------------------------------------------------------------------------- positives


def test_same_source_id_is_same_listing() -> None:
    existing = fp("J1", **BASE)
    decision = decide(
        fingerprint(make_draft(**{**BASE, "title": "Software Engineer (edited)"})), [existing]
    )
    assert decision.kind == DedupeKind.SAME_LISTING
    assert decision.rule == "source_id"
    assert decision.group_id == "J1"


def test_canonical_url_ignores_tracking_params() -> None:
    existing = fp("J1", **BASE)
    candidate = fingerprint(
        make_draft(
            **other_source(
                job_url="https://boards.greenhouse.io/acme/jobs/1001/?utm_source=linkedin#top"
            )
        )
    )
    decision = decide(candidate, [existing])
    assert decision.kind == DedupeKind.DUPLICATE
    assert decision.rule == "canonical_url"


def test_company_title_location_across_sources() -> None:
    existing = fp("J1", **BASE)
    decision = decide(fingerprint(make_draft(**other_source(location="Bangalore"))), [existing])
    assert decision.kind == DedupeKind.DUPLICATE
    assert decision.rule == "company_title_location"
    assert decision.group_id == "J1"


def test_fuzzy_title_is_secondary_signal() -> None:
    existing = fp("J1", **{**BASE, "title": "Backend Software Engineer"})
    candidate = fingerprint(make_draft(**other_source(title="Software Engineer Backend")))
    # same tokens, different order -> similarity 100 but not an exact title match.
    # extract_team gives none for either, so no conflict.
    decision = decide(candidate, [existing])
    assert decision.kind == DedupeKind.DUPLICATE
    assert decision.rule == "fuzzy_title"


def test_existing_group_is_reused() -> None:
    existing = replace(fp("J2", **BASE), group_id="G1")
    decision = decide(fingerprint(make_draft(**other_source())), [existing])
    assert decision.group_id == "G1"


def test_strongest_rule_wins() -> None:
    by_title = fp("J1", **BASE)
    by_url = fp("J2", **{**BASE, "source": "lever", "source_job_id": "L1"})
    candidate = fingerprint(make_draft(**other_source(job_url=BASE["job_url"])))
    decision = decide(candidate, [by_title, by_url])
    assert decision.rule == "canonical_url"


# ------------------------------------------------------------------------- negatives


@pytest.mark.parametrize(
    ("existing_title", "candidate_title", "why"),
    [
        ("Software Engineer", "Senior Software Engineer", "seniority"),
        ("Software Engineer", "Software Engineer Intern", "intern vs not"),
        ("Software Engineer I", "Software Engineer II", "level number"),
        ("Software Engineer (Payments)", "Software Engineer (Search)", "team"),
        ("Software Engineer - R12345", "Software Engineer - R67890", "requisition"),
    ],
)
def test_different_openings_are_not_merged(
    existing_title: str, candidate_title: str, why: str
) -> None:
    existing = fp("J1", **{**BASE, "title": existing_title})
    candidate = fingerprint(make_draft(**other_source(title=candidate_title)))
    decision = decide(candidate, [existing])
    assert decision.kind != DedupeKind.DUPLICATE, why


def test_different_city_is_not_merged() -> None:
    existing = fp("J1", **BASE)
    decision = decide(fingerprint(make_draft(**other_source(location="Mumbai"))), [existing])
    assert decision.kind == DedupeKind.NEW


def test_internship_vs_full_time_is_not_merged() -> None:
    existing = fp("J1", **{**BASE, "employment_type": EmploymentType.FULL_TIME})
    candidate = fingerprint(make_draft(**other_source(employment_type=EmploymentType.INTERNSHIP)))
    assert decide(candidate, [existing]).kind == DedupeKind.NEW


def test_full_time_and_new_grad_are_compatible() -> None:
    existing = fp("J1", **{**BASE, "employment_type": EmploymentType.FULL_TIME})
    candidate = fingerprint(make_draft(**other_source(employment_type=EmploymentType.NEW_GRAD)))
    assert decide(candidate, [existing]).kind == DedupeKind.DUPLICATE


def test_same_source_different_ids_never_auto_merge() -> None:
    """Companies post identical titles for different teams; same board, different ids."""
    existing = fp("J1", **BASE)
    candidate = fingerprint(
        make_draft(
            **{
                **BASE,
                "source_job_id": "1002",
                "job_url": "https://boards.greenhouse.io/acme/jobs/1002",
            }
        )
    )
    decision = decide(candidate, [existing])
    assert decision.kind == DedupeKind.POSSIBLE_DUPLICATE
    assert decision.group_id is None
    assert [p.job_id for p in decision.possible] == ["J1"]


def test_unknown_location_is_only_possible() -> None:
    existing = fp("J1", **BASE)
    decision = decide(fingerprint(make_draft(**other_source(location=None))), [existing])
    assert decision.kind == DedupeKind.POSSIBLE_DUPLICATE


def test_remote_listings_on_both_sides_match() -> None:
    existing = fp("J1", **{**BASE, "location": "Remote", "remote_status": RemoteStatus.REMOTE})
    candidate = fingerprint(make_draft(**other_source(location="Remote - India")))
    assert decide(candidate, [existing]).kind == DedupeKind.DUPLICATE


def test_shared_generic_url_does_not_merge_conflicting_jobs() -> None:
    generic = "https://acme.example/careers"
    existing = fp("J1", **{**BASE, "job_url": generic, "title": "Software Engineer"})
    candidate = fingerprint(
        make_draft(**other_source(job_url=generic, title="Senior Software Engineer"))
    )
    assert decide(candidate, [existing]).kind != DedupeKind.DUPLICATE


def test_different_company_is_new() -> None:
    existing = fp("J1", **BASE)
    decision = decide(fingerprint(make_draft(**other_source(company="Beta"))), [existing])
    assert decision.kind == DedupeKind.NEW


def test_moderate_similarity_is_possible_not_duplicate() -> None:
    existing = fp("J1", **{**BASE, "title": "Software Engineer Platform"})
    candidate = fingerprint(make_draft(**other_source(title="Software Engineer Platforms")))
    decision = decide(
        candidate,
        [existing],
        DedupeSettings(fuzzy_duplicate_threshold=99, fuzzy_possible_threshold=80),
    )
    assert decision.kind == DedupeKind.POSSIBLE_DUPLICATE


def test_decide_is_deterministic_and_order_independent() -> None:
    a = fp("J1", **BASE)
    b = fp(
        "J2",
        **{
            **BASE,
            "source": "lever",
            "source_job_id": "L1",
            "job_url": "https://jobs.lever.co/acme/x",
        },
    )
    candidate = fingerprint(make_draft(**other_source()))
    assert decide(candidate, [a, b]) == decide(candidate, [a, b])
    assert decide(candidate, [a, b]).kind == decide(candidate, [b, a]).kind


def test_intern_title_implies_internship() -> None:
    assert fingerprint(make_draft(title="SWE Intern")).employment_type == EmploymentType.INTERNSHIP
