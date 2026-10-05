"""Reusable contract every JobSource must satisfy.

Phase 5+ connectors call ``assert_source_contract`` from their own tests with recorded
HTTP fixtures, so all sources are held to the same rules.
"""

from __future__ import annotations

from typing import Any

from pydantic import SecretBytes, SecretStr
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from jobpilot.domain.jobs import JobDraft
from jobpilot.security.secrets import ScopedCredentials
from jobpilot.sources.base import DiscoveryQuery as Query
from jobpilot.sources.base import (
    HealthState,
    HealthStatus,
    JobSource,
    RawListing,
    SourceContext,
    SourceManifest,
)

_FORBIDDEN_ATTRIBUTE_TYPES = (ScopedCredentials, SecretStr, SecretBytes, Session, Engine)


def assert_source_contract(
    source: Any,
    ctx: SourceContext,
    query: Query,
    *,
    unconfigured_ctx: SourceContext | None = None,
    min_listings: int = 1,
) -> list[JobDraft]:
    # --- shape
    assert isinstance(source, JobSource), "must implement discover/normalize/health_check/manifest"
    manifest = source.manifest
    assert isinstance(manifest, SourceManifest)

    # --- least privilege: a source object holds no credentials or DB handles
    for name, value in vars(source).items():
        assert not isinstance(value, _FORBIDDEN_ATTRIBUTE_TYPES), (
            f"{manifest.key}.{name} holds a {type(value).__name__}; credentials and database "
            "handles must come from the per-call SourceContext"
        )

    # --- health
    health = source.health_check(ctx)
    assert isinstance(health, HealthStatus)
    assert health.source == manifest.key
    assert health.checked_at.tzinfo is not None
    if unconfigured_ctx is not None and manifest.required_secrets:
        missing = source.health_check(unconfigured_ctx)
        assert missing.state == HealthState.NOT_CONFIGURED, (
            "a missing secret must be reported as NOT_CONFIGURED, not raised"
        )

    # --- discovery
    raws = list(source.discover(query, ctx))
    assert len(raws) >= min_listings, "fixture should yield listings"
    assert all(isinstance(r, RawListing) for r in raws)
    assert all(r.source == manifest.key for r in raws)
    ids = [r.source_job_id for r in raws]
    assert len(ids) == len(set(ids)), "source_job_id must be unique within one discovery"

    # --- normalization: canonical, consistent, pure
    drafts: list[JobDraft] = []
    for raw in raws:
        draft = source.normalize(raw)
        assert isinstance(draft, JobDraft)
        assert draft.source == manifest.key
        assert draft.source_job_id == raw.source_job_id
        assert source.normalize(raw) == draft, "normalize() must be deterministic"
        drafts.append(draft)
    return drafts
