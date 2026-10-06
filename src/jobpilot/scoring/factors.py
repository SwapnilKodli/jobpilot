"""Individual scoring factors. Each is a pure function returning one `Reason`.

Rule of thumb applied everywhere: if the job (or your profile) doesn't state something,
the factor returns UNKNOWN with ``neutral_fraction`` of its weight — missing data is
neither rewarded nor punished, and the explanation says what was missing.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from jobpilot.domain.enums import EmploymentType, RemoteStatus
from jobpilot.pipeline.normalize import (
    COUNTRY_PREFIX,
    REMOTE_PREFERENCE,
    is_foreign_location,
    location_countries,
    normalize_locations,
    normalize_skills,
    normalize_title,
)
from jobpilot.scoring.config import ScoringConfig
from jobpilot.scoring.models import (
    CandidateFacts,
    Reason,
    ReasonTag,
    ScoringJob,
    SearchCriteria,
)


@dataclass(frozen=True, slots=True)
class Context:
    job: ScoringJob
    candidate: CandidateFacts
    criteria: SearchCriteria
    config: ScoringConfig
    now: datetime


def _r(
    factor: str,
    weight: float,
    fraction: float,
    tag: ReasonTag,
    explanation: str,
    **data: Any,
) -> Reason:
    fraction = min(1.0, max(0.0, fraction))
    return Reason(
        factor=factor,
        points=round(weight * fraction, 2),
        max_points=round(weight, 2),
        tag=tag,
        explanation=explanation,
        data=data,
    )


def _neutral(ctx: Context, factor: str, weight: float, why: str) -> Reason:
    return _r(factor, weight, ctx.config.neutral_fraction, ReasonTag.UNKNOWN, why)


def _contains_phrase(haystack: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", haystack) is not None


def _fmt_years(value: float) -> str:
    return f"{value:g} year" + ("" if value == 1 else "s")


# ------------------------------------------------------------------------------ factors


def role_fit(ctx: Context, w: float) -> Reason:
    phrases: dict[str, str] = {}
    for role in ctx.criteria.roles:
        for syn in ctx.config.role_synonyms.get(role, ()):
            phrases.setdefault(normalize_title(syn), role)
    for kw in ctx.criteria.include_keywords:
        phrases.setdefault(normalize_title(kw), "keyword")
    if not phrases:
        return _neutral(ctx, "role_fit", w, "No target roles or keywords set")
    title = normalize_title(ctx.job.title)
    for phrase, role in sorted(phrases.items(), key=lambda kv: -len(kv[0])):
        if _contains_phrase(title, phrase):
            return _r(
                "role_fit", w, 1.0, ReasonTag.MATCH,
                f"Title '{ctx.job.title}' matches target role {role} ('{phrase}')",
                role=role, phrase=phrase, where="title",
            )  # fmt: skip
    description = normalize_title(ctx.job.description or "")
    for phrase, role in sorted(phrases.items(), key=lambda kv: -len(kv[0])):
        if description and _contains_phrase(description, phrase):
            return _r(
                "role_fit", w, 0.5, ReasonTag.PARTIAL,
                f"Description mentions '{phrase}' ({role}) but the title does not",
                role=role, phrase=phrase, where="description",
            )  # fmt: skip
    return _r(
        "role_fit", w, 0.0, ReasonTag.MISMATCH,
        f"Title '{ctx.job.title}' does not match any target role",
        targets=sorted(set(phrases.values())),
    )  # fmt: skip


def skill_match(ctx: Context, w: float) -> Reason:
    job_skills = normalize_skills(ctx.job.skills, ctx.config.skill_aliases)
    if not job_skills:
        return _neutral(ctx, "skill_match", w, "No skills listed or found in the description")
    if not ctx.candidate.skills:
        # Unknown, not "you have none of them": the profile simply doesn't list skills yet.
        return _neutral(
            ctx, "skill_match", w, "Your profile lists no skills yet, so skills can't be compared"
        )
    matched = [s for s in job_skills if s in ctx.candidate.skills]
    missing = [s for s in job_skills if s not in ctx.candidate.skills]
    coverage = len(matched) / len(job_skills)
    tag = (
        ReasonTag.MATCH
        if coverage >= 0.75
        else ReasonTag.PARTIAL
        if matched
        else ReasonTag.MISMATCH
    )
    origin = "skills found in the description" if ctx.job.skills_extracted else "listed skills"
    explanation = f"Matched {len(matched)}/{len(job_skills)} {origin}"
    if matched:
        explanation += f": {', '.join(matched)}"
    if missing:
        explanation += f"; missing: {', '.join(missing)}"
    return _r(
        "skill_match", w, coverage, tag, explanation,
        matched=matched, missing=missing, coverage=round(coverage, 3),
        extracted=ctx.job.skills_extracted,
    )  # fmt: skip


def experience(ctx: Context, w: float) -> Reason:
    required = ctx.job.experience_min_years
    if required is None:
        why = "Job states no experience requirement"
        if ctx.job.experience_text:
            why += f" we could parse ('{ctx.job.experience_text}')"
        return _neutral(ctx, "experience", w, why)
    have = ctx.candidate.experience_years
    gap = required - have
    rules = ctx.config.experience
    data = {"required_years": required, "candidate_years": have, "gap_years": round(gap, 2)}
    if gap <= rules.full_credit_gap_years:
        return _r(
            "experience", w, 1.0, ReasonTag.MATCH,
            f"Requires {_fmt_years(required)}; you have {_fmt_years(have)} full-time",
            **data,
        )  # fmt: skip
    if gap >= rules.zero_credit_gap_years:
        fraction = 0.0
    else:
        span = rules.zero_credit_gap_years - rules.full_credit_gap_years
        fraction = 1 - (gap - rules.full_credit_gap_years) / span
    return _r(
        "experience", w, fraction,
        ReasonTag.PARTIAL if fraction > 0 else ReasonTag.MISMATCH,
        f"Requires {_fmt_years(required)}; you have {_fmt_years(have)} full-time",
        **data,
    )  # fmt: skip


def employment_type(ctx: Context, w: float) -> Reason:
    wanted = ctx.criteria.employment_types
    job_type = ctx.job.employment_type
    if not wanted:
        return _neutral(ctx, "employment_type", w, "No employment type preference set")
    if job_type == EmploymentType.UNKNOWN:
        return _neutral(ctx, "employment_type", w, "Job does not state an employment type")
    wanted_values = [t.value for t in wanted]
    if job_type in wanted:
        return _r(
            "employment_type", w, 1.0, ReasonTag.MATCH,
            f"{job_type.value} is one of your target types",
            job=job_type.value, wanted=wanted_values,
        )  # fmt: skip
    if job_type == EmploymentType.FULL_TIME and EmploymentType.NEW_GRAD in wanted:
        return _r(
            "employment_type", w, 0.5, ReasonTag.PARTIAL,
            "Full-time role; not labelled new-grad, may or may not suit a graduate",
            job=job_type.value, wanted=wanted_values,
        )  # fmt: skip
    return _r(
        "employment_type", w, 0.0, ReasonTag.MISMATCH,
        f"{job_type.value} is not one of your target types ({', '.join(wanted_values)})",
        job=job_type.value, wanted=wanted_values,
    )  # fmt: skip


def _describe_preference(pref: str) -> str:
    if pref == REMOTE_PREFERENCE:
        return "Remote"
    if pref.startswith(COUNTRY_PREFIX):
        return {"in": "India"}.get(pref.removeprefix(COUNTRY_PREFIX), pref)
    return pref.title()


def location(ctx: Context, w: float) -> Reason:
    """Ranked match against location preferences, which may be cities ("bengaluru"),
    countries ("country:in") or "remote"."""
    cities, remote_text = normalize_locations(ctx.job.location)
    is_remote = remote_text or ctx.job.remote_status == RemoteStatus.REMOTE
    countries = location_countries(ctx.job.location, cities)
    # "Remote - Mexico" is remote *for Mexico*: it does not satisfy a Remote preference.
    foreign = is_foreign_location(ctx.job.location, cities)
    open_remote = is_remote and not foreign
    prefs = ctx.criteria.locations
    rules = ctx.config.location
    for rank, pref in enumerate(prefs):
        if pref == REMOTE_PREFERENCE:
            hit = open_remote
        elif pref.startswith(COUNTRY_PREFIX):
            hit = pref.removeprefix(COUNTRY_PREFIX) in countries
        else:
            hit = pref in cities
        if hit:
            fraction = max(rules.min_preferred_fraction, 1 - rank * rules.rank_decay)
            label = _describe_preference(pref)
            if pref.startswith(COUNTRY_PREFIX) and cities:
                label += f" ({', '.join(sorted(c.title() for c in cities))})"
            return _r(
                "location", w, fraction, ReasonTag.PREFERENCE,
                f"{label} (your #{rank + 1} location preference)",
                match=pref, rank=rank + 1,
            )  # fmt: skip
    if open_remote and RemoteStatus.REMOTE in ctx.criteria.remote:
        return _r("location", w, 1.0, ReasonTag.PREFERENCE, "Remote, which you accept", remote=True)
    if not cities and not countries and not is_remote:
        return _neutral(ctx, "location", w, "Job location not stated")
    if not prefs:
        return _neutral(ctx, "location", w, "No location preferences set")
    where = ", ".join(sorted(c.title() for c in cities)) or (
        "Remote" if is_remote else ctx.job.location or "unknown"
    )
    why = (
        f"Remote, but restricted to {where}"
        if is_remote and foreign
        else f"{where} is not in your preferred locations"
    )
    return _r(
        "location", w, 0.0, ReasonTag.MISMATCH, why,
        cities=sorted(cities), remote=is_remote, foreign=foreign,
    )  # fmt: skip


def work_mode(ctx: Context, w: float) -> Reason:
    mode = ctx.job.remote_status
    wanted = ctx.criteria.remote
    if mode == RemoteStatus.UNKNOWN:
        return _neutral(ctx, "work_mode", w, "Job does not state remote/hybrid/on-site")
    if not wanted:
        return _neutral(ctx, "work_mode", w, "No work-mode preference set")
    if mode in wanted:
        return _r("work_mode", w, 1.0, ReasonTag.PREFERENCE, f"{mode.value.title()} is acceptable")
    return _r(
        "work_mode", w, 0.0, ReasonTag.MISMATCH,
        f"{mode.value.title()} is not among your accepted modes",
        mode=mode.value,
    )  # fmt: skip


def education(ctx: Context, w: float) -> Reason:
    years = sorted(ctx.job.graduation_years)
    grad = ctx.candidate.graduation_year
    if not years:
        return _neutral(ctx, "education", w, "Posting does not target a graduation year")
    if grad is None:
        return _neutral(ctx, "education", w, "Your graduation year is not in your profile")
    if grad in years:
        return _r(
            "education", w, 1.0, ReasonTag.MATCH,
            f"Targets {'/'.join(map(str, years))} graduates; you graduate in {grad}",
            targets=years, candidate=grad,
        )  # fmt: skip
    return _r(
        "education", w, 0.0, ReasonTag.MISMATCH,
        f"Targets {'/'.join(map(str, years))} graduates; you graduate in {grad}",
        targets=years, candidate=grad,
    )  # fmt: skip


def salary(ctx: Context, w: float) -> Reason:
    offer = ctx.job.salary
    cand = ctx.candidate
    if offer is None:
        return _neutral(ctx, "salary", w, "Salary not listed")
    if cand.salary_currency is None:
        return _neutral(ctx, "salary", w, "No salary expectation in your profile")
    if offer.currency != cand.salary_currency:
        return _neutral(
            ctx,
            "salary",
            w,
            f"Listed in {offer.currency}; your expectation is {cand.salary_currency}",
        )
    lo, hi = offer.annualized()
    top = hi if hi is not None else lo
    assert top is not None  # Salary guarantees one bound
    if (
        ctx.job.employment_type == EmploymentType.INTERNSHIP
        and cand.min_monthly_stipend is not None
    ):
        expected, offered, unit = cand.min_monthly_stipend, top / 12, "month"
    elif cand.min_annual_salary is not None:
        expected, offered, unit = cand.min_annual_salary, top, "year"
    else:
        return _neutral(ctx, "salary", w, "No matching salary expectation for this job type")
    data = {"offered_top": round(offered, 2), "expected_min": expected, "per": unit}
    if offered >= expected:
        return _r(
            "salary", w, 1.0, ReasonTag.MATCH,
            f"Up to {offer.currency} {offered:,.0f}/{unit} meets your minimum {expected:,.0f}",
            **data,
        )  # fmt: skip
    return _r(
        "salary", w, 0.0, ReasonTag.MISMATCH,
        f"Up to {offer.currency} {offered:,.0f}/{unit} is below your minimum {expected:,.0f}",
        **data,
    )  # fmt: skip


def company(ctx: Context, w: float) -> Reason:
    tier = ctx.job.company_tier
    overlap = sorted(
        {t.casefold() for t in ctx.job.company_tags} & set(ctx.candidate.preferred_company_tags)
    )
    if tier is None and not overlap:
        return _neutral(ctx, "company", w, "No company rating or matching tags")
    base = tier / 5 if tier is not None else ctx.config.neutral_fraction
    parts = [f"your rating {tier}/5"] if tier is not None else []
    if overlap:
        base = min(1.0, base + 0.25)
        parts.append(f"tagged {', '.join(overlap)}")
    return _r(
        "company", w, base, ReasonTag.BONUS if overlap or (tier or 0) >= 4 else ReasonTag.PARTIAL,
        "Company: " + "; ".join(parts),
        tier=tier, tags=overlap,
    )  # fmt: skip


def recency(ctx: Context, w: float) -> Reason:
    posted = ctx.job.posted_at
    if posted is None:
        return _neutral(ctx, "recency", w, "Posting date unknown")
    age = max(0.0, (ctx.now - posted).total_seconds() / 86400)
    rules = ctx.config.recency
    if age <= rules.full_credit_days:
        fraction, tag = 1.0, ReasonTag.MATCH
    elif age >= rules.zero_credit_days:
        fraction, tag = 0.0, ReasonTag.MISMATCH
    else:
        span = rules.zero_credit_days - rules.full_credit_days
        fraction, tag = 1 - (age - rules.full_credit_days) / span, ReasonTag.PARTIAL
    return _r("recency", w, fraction, tag, f"Posted {age:.0f} days ago", age_days=round(age, 1))


FACTORS: dict[str, Callable[[Context, float], Reason]] = {
    "role_fit": role_fit,
    "skill_match": skill_match,
    "experience": experience,
    "employment_type": employment_type,
    "location": location,
    "work_mode": work_mode,
    "education": education,
    "salary": salary,
    "company": company,
    "recency": recency,
}
