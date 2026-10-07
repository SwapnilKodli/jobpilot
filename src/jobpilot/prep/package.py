"""Application package builder (deterministic; an LLM writer can replace the wording later
behind the same claim gate).

Everything said about the candidate is assembled from verified facts and verbatim proof
points, with the fact ids recorded. Every generated text is then run through
``check_claims`` (cited facts verified, no blocked values, no unsupported numbers); any
finding keeps the package out of review until a human looks at it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from jobpilot.pipeline.normalize import fold
from jobpilot.prep.proof import Phrase, introduction, proof_sentence, rank_proof_points
from jobpilot.prep.strategy import ApplicationStrategy, ResumeChoice
from jobpilot.profile.claims import blocked_values, check_claims, normalise
from jobpilot.profile.models import CandidateProfile, ResumeVariant
from jobpilot.services.applications import AnswerItem, MaterialsInput

GENERATOR = "template:v0"
_COVER_LETTER_ASKED = re.compile(r"(?i)cover\s+letter")


@dataclass(frozen=True, slots=True)
class JobContext:
    title: str
    company: str
    description: str | None
    skills: tuple[str, ...]
    roles: tuple[str, ...] = ()


def choose_resume(
    variants: Sequence[ResumeVariant], job: JobContext, files_present: set[str]
) -> ResumeChoice | None:
    """The variant whose target roles and tags overlap the job most (files must exist)."""
    candidates = [v for v in variants if v.key in files_present]
    if not candidates:
        return None
    wanted = {fold(s) for s in (*job.skills, *job.roles)} | set(fold(job.title).split())

    def overlap(v: ResumeVariant) -> int:
        return 2 * len(set(v.target_roles) & set(job.roles)) + len(
            {fold(t) for t in v.tags} & wanted
        )

    best = max(candidates, key=overlap)
    hits = overlap(best)
    reason = (
        f"best overlap with this job ({hits} role/tag matches)"
        if len(candidates) > 1
        else "only resume variant configured"
    )
    return ResumeChoice(key=best.key, label=best.label, file=str(best.file), reason=reason)


def _join(*phrases: Phrase | None) -> Phrase:
    parts = [p for p in phrases if p is not None]
    text = " ".join(p.text for p in parts)
    facts = tuple(dict.fromkeys(f for p in parts for f in p.fact_ids))
    return Phrase(text, facts)


def build_package(
    profile: CandidateProfile, job: JobContext, strategy: ApplicationStrategy
) -> tuple[MaterialsInput, list[dict[str, Any]]]:
    """Returns the materials and the guard findings (empty = ready for review)."""
    context = [job.title, *job.skills, *(job.roles), job.description or ""]
    points = rank_proof_points(profile, context)
    intro = introduction(profile)
    proofs = [proof_sentence(profile, p) for p in points[:2]]
    # A whole fact is quoted only if it contains no unconfirmed value (e.g. a disputed metric).
    blocked = blocked_values(profile)
    top_fact = next(
        (
            record
            for p in points
            if (record := profile.fact_record(p.fact_id)) is not None
            and not any(value in normalise(record.text) for value in blocked)
        ),
        None,
    )

    texts: dict[str, Phrase] = {}
    why = _join(
        Phrase(f"The {job.title} role at {job.company} lines up with what I have been doing.", ()),
        Phrase(f"{intro.text}.", intro.fact_ids) if intro else None,
        *proofs,
    )
    texts["answer:why"] = why
    answers = [
        AnswerItem(
            question="Why are you interested in this role?", answer=why.text, fact_ids=why.fact_ids
        )
    ]
    if top_fact is not None:
        texts["answer:project"] = Phrase(top_fact.text, (top_fact.id,))
        answers.append(
            AnswerItem(
                question="Tell us about relevant experience or a project.",
                answer=top_fact.text,
                fact_ids=(top_fact.id,),
            )
        )
    for std in profile.standard_answers:
        answers.append(AnswerItem(question=std.question, answer=std.answer, fact_ids=(std.id,)))
        texts[f"answer:{std.id}"] = Phrase(std.answer, (std.id,))

    recruiter = _join(
        Phrase(f"Hi, I have applied for the {job.title} role at {job.company}.", ()),
        Phrase(f"{intro.text}.", intro.fact_ids) if intro else None,
        proofs[0] if proofs else None,
        Phrase("Happy to share more if useful.", ()),
    )
    texts["recruiter_message"] = recruiter

    cover: Phrase | None = None
    if job.description and _COVER_LETTER_ASKED.search(job.description):
        cover = _join(
            Phrase(f"Dear {job.company} team,\n\nI am applying for the {job.title} role.", ()),
            Phrase(f"{intro.text}.", intro.fact_ids) if intro else None,
            *proofs,
            Phrase("\n\nI would welcome the chance to discuss how I can help.", ()),
        )
        texts["cover_letter"] = cover

    job_sources = [job.title, job.company, job.description or ""]
    findings: list[dict[str, Any]] = []
    for name, phrase in texts.items():
        for v in check_claims(profile, phrase.fact_ids, phrase.text, other_sources=job_sources):
            findings.append(
                {"text": name, "kind": v.kind.value, "fact_id": v.fact_id, "detail": v.detail}
            )

    materials = MaterialsInput(
        generator=GENERATOR,
        resume_reason=(
            f"{strategy.resume.label}: {strategy.resume.reason}" if strategy.resume else None
        ),
        match_explanation="\n".join(strategy.reasons) or None,
        concerns=tuple(strategy.concerns),
        cover_letter=cover.text if cover else None,
        answers=tuple(answers),
        recruiter_message=recruiter.text,
        guard_findings=tuple(findings),
    )
    return materials, findings
