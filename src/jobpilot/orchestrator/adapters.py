"""Conversions between stored rows and the pure layers' inputs."""

from __future__ import annotations

from jobpilot.config.models import CompanyEntry, SearchProfileConfig
from jobpilot.domain.jobs import Salary
from jobpilot.profile.models import CandidateProfile
from jobpilot.scoring.config import ScoringConfig
from jobpilot.scoring.models import ScoringJob
from jobpilot.sources.base import DiscoveryQuery
from jobpilot.storage.models import Job


def scoring_job(job: Job, company: CompanyEntry | None) -> ScoringJob:
    salary = None
    if job.salary_currency and (job.salary_min is not None or job.salary_max is not None):
        salary = Salary(
            min_amount=job.salary_min,
            max_amount=job.salary_max,
            currency=job.salary_currency,
            **({"period": job.salary_period} if job.salary_period else {}),
        )
    enriched = (job.source_metadata or {}).get("enriched", ())
    return ScoringJob(
        title=job.title,
        description=job.description,
        skills=tuple(job.skills or ()),
        skills_extracted="skills" in enriched,
        employment_type=job.employment_type,
        experience_min_years=job.experience_min_years,
        experience_text=job.experience_text,
        location=job.location,
        remote_status=job.remote_status,
        salary=salary,
        posted_at=job.posted_at,
        graduation_years=tuple(job.graduation_years or ()),
        company_tier=company.tier if company else None,
        company_tags=company.tags if company else (),
    )


def discovery_query(
    search: SearchProfileConfig,
    scoring: ScoringConfig,
    companies: tuple[CompanyEntry, ...],
    profile: CandidateProfile | None,
    max_results: int,
) -> DiscoveryQuery:
    """What sources are asked for. Keywords: the profile's explicit include list, else the
    synonyms of its target roles."""
    keywords = list(search.keywords.include)
    if not keywords:
        for role in search.roles or (profile.preferences.roles if profile else ()):
            keywords.extend(scoring.role_synonyms.get(role, ()))
    locations = search.locations or (profile.preferences.locations if profile else ())
    return DiscoveryQuery(
        keywords=tuple(dict.fromkeys(keywords)),
        locations=tuple(locations),
        remote=search.remote,
        employment_types=search.employment_types,
        companies=companies,
        posted_within_days=search.posted_within_days,
        max_results=max_results,
    )
