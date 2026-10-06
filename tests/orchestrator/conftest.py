"""Builds a self-contained JobPilot environment (config + DB) in a temp directory."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jobpilot.config.loader import ConfigBundle
from jobpilot.config.models import SearchProfileConfig, SourcesConfig
from jobpilot.config.settings import AppSettings
from jobpilot.domain.clock import FixedClock
from jobpilot.orchestrator.http import no_http
from jobpilot.orchestrator.manager import Manager
from jobpilot.scoring.config import ScoringConfig
from jobpilot.security.secrets import EnvSecretProvider
from jobpilot.sources.registry import SourceRegistry
from jobpilot.storage import models as m
from jobpilot.storage.db import create_schema, make_engine, make_session_factory
from tests.conftest import T0

SCORING = {
    "role_synonyms": {
        "software_engineer": ["software engineer", "software developer"],
        "ml_engineer": ["machine learning engineer", "ml engineer"],
    },
    "skill_vocabulary": ["python", "sql", "react", "kubernetes"],
    "blockers": {"disallowed_title_levels": ["senior", "staff", "lead", "l3"]},
}

PROFILE = {
    "education": [{"id": "edu1", "graduation_year": 2027}],
    "skills": {
        "languages": ["Python", "SQL"],
        "provenance": {"source": "resume", "status": "verified"},
    },
    "preferences": {
        "roles": ["software_engineer"],
        "locations": ["Bengaluru", "India", "Remote"],
        "remote": ["REMOTE", "HYBRID", "ONSITE"],
    },
}


@dataclass
class Env:
    root: Path
    sources: dict[str, Any] = field(default_factory=dict)
    source_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    search: dict[str, Any] = field(default_factory=dict)
    orchestrator: dict[str, Any] = field(
        default_factory=lambda: {
            "source_timeout_seconds": 5,
            "retry": {"max_attempts": 3, "backoff_seconds": 2, "backoff_multiplier": 2},
        }
    )
    environ: dict[str, str] = field(default_factory=dict)
    clock: FixedClock = field(default_factory=lambda: FixedClock(T0))
    sleeps: list[float] = field(default_factory=list)
    with_profile: bool = True
    http: Any = None
    companies: list[dict[str, Any]] = field(default_factory=list)
    _factory: sessionmaker[Session] | None = None

    @property
    def db_path(self) -> Path:
        return self.root / "data" / "jobpilot.db"

    def add(self, source: Any, **settings: Any) -> Any:
        key = source.manifest.key
        self.sources[key] = source
        self.source_settings[key] = {"enabled": True, **settings}
        return source

    def bundle(self) -> ConfigBundle:
        profile_path = self.root / "data" / "profile" / "profile.yaml"
        if self.with_profile:
            profile_path.parent.mkdir(parents=True, exist_ok=True)
            profile_path.write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
        elif profile_path.exists():
            profile_path.unlink()
        settings = AppSettings(
            paths={"profile": profile_path, "data_dir": self.root / "data"},
            database={"path": self.db_path},
            logging={"file": None, "console": False},
            orchestrator=self.orchestrator,
        )
        search = SearchProfileConfig.model_validate(
            {
                "name": "swe",
                "roles": ["software_engineer"],
                "employment_types": ["INTERNSHIP", "NEW_GRAD", "FULL_TIME"],
                "max_experience_years": 1,
                "selection": {"min_score": 50, "max_application_packages": 5},
                **self.search,
            }
        )
        return ConfigBundle(
            root=self.root,
            settings=settings,
            sources=SourcesConfig.model_validate(
                {"sources": self.source_settings, "companies": self.companies}
            ),
            scoring=ScoringConfig.model_validate(SCORING),
            search_profiles={search.name: search},
        )

    def factory(self) -> sessionmaker[Session]:
        if self._factory is None:
            engine = make_engine(self.db_path)
            create_schema(engine)
            self._factory = make_session_factory(engine)
        return self._factory

    def manager(self) -> Manager:
        registry = SourceRegistry()
        for key, source in self.sources.items():
            registry.register(key, lambda _s, src=source: src)
        return Manager(
            self.bundle(),
            self.factory(),
            registry,
            EnvSecretProvider(self.environ),
            http_factory=(lambda _m, _s: self.http) if self.http else no_http,
            clock=self.clock,
            sleep=self.sleeps.append,
        )

    def run(self, **kw: Any) -> Any:
        return self.manager().run("swe", **kw)

    def count(self, model: Any, *where: Any) -> int:
        with self.factory()() as s:
            return int(s.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    def query(self, fn: Callable[[Session], Any]) -> Any:
        with self.factory()() as s:
            return fn(s)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(root=tmp_path)


__all__ = ["Env", "m"]
