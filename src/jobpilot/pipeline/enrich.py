"""Deterministic enrichment: fill structured fields that sources leave empty.

Most ATS feeds give a title, a location and an HTML/plain description — no structured
skills, experience or batch year. Without enrichment those factors would all score as
"unknown" and the score could not tell a realistic match from an unrealistic one.

Rules:
* Only fields the source left empty are filled; source-provided values always win.
* Extraction uses explicit patterns and a configured vocabulary — nothing is inferred
  beyond what the text literally says.
* Every filled field is listed in ``source_metadata["enriched"]`` so the score
  explanation can say where a value came from.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.domain.jobs import JobDraft
from jobpilot.pipeline.normalize import (
    extract_graduation_years,
    extract_levels,
    fold,
    normalize_locations,
    normalize_skill,
    normalize_title,
    parse_experience_years,
)

_SENTENCE: Final = re.compile(r"(?<=[.!?;])\s+|\n+|\s*[•·▪]\s+")  # not "-": "0 - 2 years"
_EXPERIENCE_WORD: Final = re.compile(r"(?i)\bexp(erience|\.)?\b")
_HYBRID: Final = re.compile(r"(?i)\bhybrid\b")


def extract_skills(
    text: str, vocabulary: Sequence[str], aliases: Mapping[str, str] | None = None
) -> list[str]:
    """Vocabulary terms that appear as whole words in `text`, in vocabulary order."""
    haystack = fold(text)
    found: dict[str, None] = {}
    for term in vocabulary:
        pattern = rf"(?<![\w+#.]){re.escape(term)}(?![\w+#])"
        if re.search(pattern, haystack):
            found.setdefault(normalize_skill(term, aliases), None)
    return list(found)


def experience_from_description(description: str) -> tuple[float | None, float | None]:
    """Only sentences that talk about experience are considered, so "10+ years of
    history" in a company blurb is not read as a requirement."""
    for sentence in _SENTENCE.split(description):
        if _EXPERIENCE_WORD.search(sentence):
            lo, hi = parse_experience_years(sentence)
            if lo is not None or hi is not None:
                return lo, hi
    return None, None


def enrich(
    draft: JobDraft,
    *,
    skill_vocabulary: Sequence[str] = (),
    skill_aliases: Mapping[str, str] | None = None,
) -> JobDraft:
    updates: dict[str, Any] = {}
    filled: list[str] = []
    description = draft.description or ""

    if draft.experience_min_years is None and draft.experience_max_years is None:
        lo, hi = parse_experience_years(draft.experience_text)
        if lo is None and hi is None and description:
            lo, hi = experience_from_description(description)
        if lo is not None or hi is not None:
            updates["experience_min_years"] = lo
            updates["experience_max_years"] = hi
            filled.append("experience")

    if not draft.graduation_years:
        years = extract_graduation_years(f"{draft.title}\n{description}")
        if years:
            updates["graduation_years"] = tuple(sorted(years))
            filled.append("graduation_years")

    if draft.employment_type == EmploymentType.UNKNOWN:
        levels = extract_levels(normalize_title(draft.title))
        if "intern" in levels:
            updates["employment_type"] = EmploymentType.INTERNSHIP
            filled.append("employment_type")
        elif "new_grad" in levels:
            updates["employment_type"] = EmploymentType.NEW_GRAD
            filled.append("employment_type")

    if draft.remote_status == RemoteStatus.UNKNOWN and draft.location:
        _, remote = normalize_locations(draft.location)
        if _HYBRID.search(draft.location):
            updates["remote_status"] = RemoteStatus.HYBRID
            filled.append("remote_status")
        elif remote:
            updates["remote_status"] = RemoteStatus.REMOTE
            filled.append("remote_status")

    if not draft.skills and description and skill_vocabulary:
        skills = extract_skills(description, skill_vocabulary, skill_aliases)
        if skills:
            updates["skills"] = tuple(skills)
            filled.append("skills")

    if not filled:
        return draft
    metadata = dict(draft.source_metadata)
    metadata["enriched"] = sorted(set(filled) | set(metadata.get("enriched", ())))
    updates["source_metadata"] = metadata
    return draft.model_copy(update=updates)
