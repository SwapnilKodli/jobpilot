"""The claim gate: may this text be said about the candidate?

Application material (Phase 9) must call ``check_claims`` with the fact ids it cites and
the text it produced. It fails when:

* a cited fact does not exist (``unknown_fact``),
* a cited fact, or its parent, is not ``verified`` (``unverified_fact``),
* the text contains a value recorded as an unconfirmed claim anywhere in the profile
  (``blocked_value``) — e.g. a disputed metric, even if the citation looks innocent.

Pure functions, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from jobpilot.profile.models import CandidateProfile, FactRecord


class ViolationKind(StrEnum):
    UNKNOWN_FACT = "unknown_fact"
    UNVERIFIED_FACT = "unverified_fact"
    BLOCKED_VALUE = "blocked_value"
    UNSUPPORTED_NUMBER = "unsupported_number"


@dataclass(frozen=True, slots=True)
class ClaimViolation:
    kind: ViolationKind
    fact_id: str | None
    detail: str


def normalise(text: str) -> str:
    text = text.casefold().replace("×", "x")
    text = re.sub(r"[–—-]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


_NUMBER = re.compile(r"\d[\d,.]*\d|\d")


def numbers_in(text: str) -> set[str]:
    """Numbers as written, normalised: '2,647' -> '2647', '₹1.02' -> '1.02'."""
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUMBER.finditer(text)}


def unsupported_numbers(text: str, sources: Iterable[str]) -> list[str]:
    """Numbers in `text` that appear in none of `sources` — invented metrics."""
    supported: set[str] = set()
    for source in sources:
        supported |= numbers_in(source)
    return sorted(numbers_in(text) - supported)


def claimable_fact_ids(profile: CandidateProfile) -> frozenset[str]:
    return frozenset(r.id for r in profile.iter_fact_records() if r.usable)


def needs_review(profile: CandidateProfile) -> list[FactRecord]:
    """Facts that cannot be used yet, in profile order (for REVIEW.md / the dashboard)."""
    return [r for r in profile.iter_fact_records() if not r.usable]


def blocked_values(profile: CandidateProfile) -> dict[str, FactRecord]:
    """Unconfirmed value claims (normalised value -> record). These may not appear in
    generated text at all until confirmed."""
    out: dict[str, FactRecord] = {}
    claim_ids = {
        c.id
        for section in (profile.experience, profile.projects, profile.education, profile.leadership)
        for item in section
        for b in item.bullets
        for c in b.claims
    }
    for record in profile.iter_fact_records():
        if record.id in claim_ids and not record.usable:
            out[normalise(record.text)] = record
    return out


def check_claims(
    profile: CandidateProfile,
    cited_fact_ids: Iterable[str],
    text: str,
    *,
    other_sources: Iterable[str] = (),
) -> list[ClaimViolation]:
    """``other_sources`` are non-candidate texts the output may legitimately quote numbers
    from (the job posting, a sourced research note). Every number in ``text`` must appear
    in a cited fact or one of those sources."""
    records = {r.id: r for r in profile.iter_fact_records()}
    cited = list(dict.fromkeys(cited_fact_ids))
    violations: list[ClaimViolation] = []
    for fact_id in cited:
        record = records.get(fact_id)
        if record is None:
            violations.append(
                ClaimViolation(ViolationKind.UNKNOWN_FACT, fact_id, "no such fact in the profile")
            )
        elif not record.usable:
            why = record.provenance.note or record.provenance.status.value
            if record.provenance.usable and not record.parent_usable:
                why = f"parent {record.parent_id} is not verified"
            violations.append(ClaimViolation(ViolationKind.UNVERIFIED_FACT, fact_id, why))
    supporting = [records[f].text for f in cited if f in records and records[f].usable]
    for number in unsupported_numbers(text, [*supporting, *other_sources]):
        violations.append(
            ClaimViolation(
                ViolationKind.UNSUPPORTED_NUMBER, None, f"{number!r} is not in any cited source"
            )
        )
    haystack = normalise(text)
    for value, record in blocked_values(profile).items():
        if value and value in haystack:
            conflict = record.provenance.conflicts_with
            detail = f"{record.text!r} is unconfirmed" + (
                f" (other source: {conflict})" if conflict else ""
            )
            violations.append(ClaimViolation(ViolationKind.BLOCKED_VALUE, record.id, detail))
    return violations
