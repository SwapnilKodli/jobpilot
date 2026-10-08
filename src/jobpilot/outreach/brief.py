"""The research brief that must exist before any email is written.

If there is no sourced signal, no verified proof that overlaps the company, or no sourced
email for the chosen person, the brief is insufficient and no email is drafted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from jobpilot.outreach.config import TargetingConfig
from jobpilot.outreach.people import PersonIn
from jobpilot.prep.proof import rank_proof_points
from jobpilot.profile.models import CandidateProfile, ProofPoint

_SIGNAL_ORDER = {"problem": 0, "hiring": 1, "product": 2, "funding": 3, "news": 4, "note": 5}
_STRUCTURE = {"problem": "C", "hiring": "B", "product": "A"}


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    id: str
    kind: str
    text: str
    source_url: str


@dataclass(slots=True)
class ResearchBrief:
    company: str
    person: PersonIn | None
    signal: EvidenceRef | None
    context: list[EvidenceRef]
    angle: list[str]
    proofs: list[ProofPoint]
    structure: str
    confidence: str
    insufficiency: list[str] = field(default_factory=list)

    @property
    def sufficient(self) -> bool:
        return not self.insufficiency

    def why_me(self) -> list[str]:
        return [p.text for p in self.proofs]

    def to_dict(self) -> dict[str, object]:
        return {
            "company": self.company,
            "person": self.person.model_dump() if self.person else None,
            "signal": asdict(self.signal) if self.signal else None,
            "context": [asdict(e) for e in self.context],
            "angle": self.angle,
            "why_swapnil_is_relevant": self.why_me(),
            "proof_ids": [p.id for p in self.proofs],
            "proof_fact_ids": [p.fact_id for p in self.proofs],
            "structure": self.structure,
            "confidence": self.confidence,
            "sources": sorted({e.source_url for e in self.context}),
            "insufficient": self.insufficiency,
        }


def build_brief(
    profile: CandidateProfile,
    company: str,
    evidence: Sequence[EvidenceRef],
    overlap: Sequence[str],
    person: PersonIn | None,
    config: TargetingConfig,
) -> ResearchBrief:
    ordered = sorted(evidence, key=lambda e: _SIGNAL_ORDER.get(e.kind, 9))
    signal = ordered[0] if ordered else None
    terms = [*overlap, *(e.text for e in evidence)]
    proofs = [
        p
        for p in rank_proof_points(profile, terms)
        if not config.require_proof_overlap or set(p.tags) & set(overlap)
    ][:2]
    missing: list[str] = []
    if signal is None:
        missing.append("no sourced signal about the company")
    if config.require_proof_overlap and not overlap:
        missing.append("none of your proof points overlaps what this company does")
    if not proofs:
        missing.append("no verified proof point to cite")
    if person is None:
        missing.append("no person identified (add one to data/outreach/people.yaml)")
    elif person.email is None:
        missing.append(f"no sourced email for {person.full_name} ({person.role})")
    structure = _STRUCTURE.get(signal.kind, "D") if signal else "D"
    confidence = (
        "high"
        if len(overlap) >= 2 and signal and signal.kind in {"hiring", "problem"}
        else ("medium" if overlap else "low")
    )
    return ResearchBrief(
        company=company,
        person=person,
        signal=signal,
        context=list(ordered),
        angle=list(overlap),
        proofs=proofs,
        structure=structure,
        confidence=confidence,
        insufficiency=missing,
    )
