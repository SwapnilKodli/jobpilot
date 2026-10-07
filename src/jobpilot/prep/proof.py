"""Turning verified profile facts into sentences — without saying anything new.

Every sentence produced here is a ``Phrase``: text plus the fact ids it rests on, so the
claim gate can check it. Candidate wording comes only from structured fields (degree,
institution, role, organisation) and from proof points, which are verbatim excerpts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from jobpilot.pipeline.normalize import fold
from jobpilot.profile.models import CandidateProfile, Experience, ProofPoint


@dataclass(frozen=True, slots=True)
class Phrase:
    text: str
    fact_ids: tuple[str, ...]


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text[:2] != text[:2].upper() else text


def _terms(values: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for value in values:
        folded = fold(value)
        out.add(folded)
        out.update(re.findall(r"[a-z0-9+#.]+", folded))
    return {t for t in out if len(t) > 1}


def rank_proof_points(profile: CandidateProfile, context: Iterable[str]) -> list[ProofPoint]:
    """Usable proof points, most relevant to `context` (job title, skills, signal text)
    first; ties keep the profile's own order."""
    wanted = _terms(context)
    points = [p for p in profile.usable_proof_points() if p.form == "action"]

    def relevance(point: ProofPoint) -> int:
        tags = _terms(point.tags)
        words = _terms([point.text])
        return 3 * len(tags & wanted) + len(words & wanted)

    order = {p.id: i for i, p in enumerate(points)}
    return sorted(points, key=lambda p: (-relevance(p), order[p.id]))


def _current_experience(profile: CandidateProfile) -> Experience | None:
    usable = {r.id for r in profile.iter_fact_records() if r.usable}
    current = [e for e in profile.experience if e.end is None and e.id in usable]
    return current[0] if current else None


def short_org(organization: str) -> str:
    return re.split(r"\s+[—–-]\s+", organization, maxsplit=1)[0].strip()  # noqa: RUF001 - dashes on purpose


def role_phrase(role: str) -> str:
    """'AI Product Engineer, Intern' -> 'AI Product Engineer intern'."""
    return re.sub(r",\s*Intern$", " intern", role.strip(), flags=re.IGNORECASE)


def introduction(profile: CandidateProfile) -> Phrase | None:
    """'I'm a Computer Science Engineering student at X (graduating 2027) and an AI Product
    Engineer intern at Revspot' — from verified education/experience fields only."""
    usable = {r.id for r in profile.iter_fact_records() if r.usable}
    parts: list[str] = []
    facts: list[str] = []
    education = [e for e in profile.education if e.id in usable and e.stated_graduation_year]
    if education:
        edu = max(education, key=lambda e: e.stated_graduation_year or 0)
        subject = edu.field_of_study or edu.degree
        if subject and edu.institution:
            year = edu.stated_graduation_year
            when = f"graduating {year}" if edu.graduation_is_expected else f"{year} graduate"
            parts.append(f"a {subject} student at {edu.institution} ({when})")
            facts.append(edu.id)
    job = _current_experience(profile)
    if job is not None:
        role = role_phrase(job.role)
        article = "an" if role[:1].lower() in "aeiou" else "a"
        parts.append(f"{article} {role} at {short_org(job.organization)}")
        facts.append(job.id)
    if not parts:
        return None
    return Phrase("I'm " + " and ".join(parts), tuple(facts))


def proof_sentence(profile: CandidateProfile, point: ProofPoint) -> Phrase:
    """'At Revspot I built a compiler …' — the excerpt is quoted, only re-cased."""
    record = profile.fact_record(point.fact_id)
    parent_id = record.parent_id if record else None
    lead = ""
    facts = [point.fact_id]
    if parent_id:
        exp = next((e for e in profile.experience if e.id == parent_id), None)
        proj = next((p for p in profile.projects if p.id == parent_id), None)
        lead_role = next((x for x in profile.leadership if x.id == parent_id), None)
        if exp is not None:
            lead = f"At {short_org(exp.organization)}, I "
            facts.append(exp.id)
        elif proj is not None:
            lead = f"In {short_org(proj.name)}, I "
            facts.append(proj.id)
        elif lead_role is not None:
            lead = f"At {lead_role.organization}, I "
            facts.append(lead_role.id)
    text = point.text.rstrip(". ")
    detail = next(
        (
            d
            for d in profile.usable_proof_points()
            if d.form == "detail" and d.fact_id == point.fact_id
        ),
        None,
    )
    if detail is not None:
        text = f"{text} ({detail.text.rstrip('. ')})"
    if lead:
        return Phrase(f"{lead}{lower_first(text)}.", tuple(facts))
    return Phrase(f"{text}.", tuple(facts))
