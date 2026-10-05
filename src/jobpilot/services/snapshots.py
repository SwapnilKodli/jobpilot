"""Persist the configuration a run used, so every score can be traced to its inputs."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobpilot.config.hashing import model_hash
from jobpilot.config.models import SearchProfileConfig
from jobpilot.domain.clock import Clock
from jobpilot.profile.loader import LoadedProfile
from jobpilot.storage.models import CandidateProfileSnapshot, SearchProfile


class SnapshotService:
    def __init__(self, session: Session, clock: Clock) -> None:
        self._s = session
        self._clock = clock

    def search_profile(self, config: SearchProfileConfig) -> SearchProfile:
        """Upsert by name; the YAML file stays the source of truth."""
        row = self._s.scalars(
            select(SearchProfile).where(SearchProfile.name == config.name)
        ).first()
        digest = model_hash(config)
        if row is None:
            row = SearchProfile(name=config.name)
            self._s.add(row)
        if row.config_hash != digest:
            row.config = config.model_dump(mode="json")
            row.config_hash = digest
            row.updated_at = self._clock.now()
        row.description = config.description
        row.schedule = config.schedule
        row.enabled = config.enabled
        self._s.flush()
        return row

    def candidate_profile(self, loaded: LoadedProfile) -> CandidateProfileSnapshot:
        """Immutable snapshot keyed by content hash (an unchanged profile reuses its row)."""
        row = self._s.scalars(
            select(CandidateProfileSnapshot).where(
                CandidateProfileSnapshot.content_hash == loaded.content_hash
            )
        ).first()
        if row is None:
            row = CandidateProfileSnapshot(
                content_hash=loaded.content_hash,
                content=loaded.profile.model_dump(mode="json"),
                source_path=str(loaded.source_path),
                created_at=self._clock.now(),
            )
            self._s.add(row)
            self._s.flush()
        return row
