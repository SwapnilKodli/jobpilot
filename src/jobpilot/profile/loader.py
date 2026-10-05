"""Load and validate the human-edited profile and resume index.

The loader reports what is missing; it never fills anything in.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from jobpilot.config.hashing import content_hash
from jobpilot.config.loader import read_yaml
from jobpilot.profile.models import CandidateProfile, ResumeIndex, ResumeVariant


@dataclass(frozen=True, slots=True)
class LoadedProfile:
    profile: CandidateProfile
    content_hash: str
    source_path: Path


def load_profile(path: Path) -> LoadedProfile:
    data = read_yaml(path, required=True)
    profile = CandidateProfile.model_validate(data)
    return LoadedProfile(
        profile=profile,
        content_hash=content_hash(profile.model_dump(mode="json")),
        source_path=path,
    )


def completeness_report(profile: CandidateProfile) -> list[str]:
    """Human-readable list of fields that are empty. Used to prompt you, never to infer."""
    missing: list[str] = []
    ident = profile.identity
    for field in ("full_name", "email", "location"):
        if getattr(ident, field) is None:
            missing.append(f"identity.{field}")
    if not profile.education:
        missing.append("education")
    elif profile.graduation_year() is None:
        missing.append("education[].graduation or graduation_year")
    if not profile.skills.all():
        missing.append("skills")
    if not (profile.experience or profile.projects):
        missing.append("experience or projects")
    prefs = profile.preferences
    for field in ("roles", "employment_types", "locations", "remote"):
        if not getattr(prefs, field):
            missing.append(f"preferences.{field}")
    if profile.work_authorization.needs_sponsorship is None:
        missing.append("work_authorization.needs_sponsorship")
    return missing


@dataclass(frozen=True, slots=True)
class ResolvedResume:
    variant: ResumeVariant
    path: Path
    sha256: str | None  # None when the file is missing


def load_resume_index(path: Path) -> ResumeIndex:
    data = read_yaml(path, required=False)
    return ResumeIndex.model_validate(data or {})


def resolve_resumes(index: ResumeIndex, base_dir: Path) -> list[ResolvedResume]:
    """Resolve variant files relative to `base_dir` and hash them. Paths may not escape it."""
    base = base_dir.resolve()
    out: list[ResolvedResume] = []
    for variant in index.variants:
        file_path = (base / variant.file).resolve()
        if not file_path.is_relative_to(base):
            raise ValueError(f"resume {variant.key!r} points outside {base_dir}")
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest() if file_path.is_file() else None
        out.append(ResolvedResume(variant=variant, path=file_path, sha256=digest))
    return out
