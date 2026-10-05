"""Read YAML configuration into validated models.

Each concern has its own file so they can change independently:
settings, sources/companies, scoring, search profiles. Profile and resumes are loaded by
``jobpilot.profile.loader`` from the git-ignored data directory. Secrets are never here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from jobpilot.config.models import SearchProfileConfig, SourcesConfig
from jobpilot.config.settings import AppSettings, load_settings
from jobpilot.domain.errors import ConfigError
from jobpilot.scoring.config import ScoringConfig


def read_yaml(path: Path, *, required: bool) -> dict[str, Any]:
    if not path.is_file():
        if required:
            raise ConfigError(f"missing file: {path}")
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _validate[M: (SourcesConfig, ScoringConfig, SearchProfileConfig)](
    model: type[M], data: dict[str, Any], path: Path
) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from None


def load_sources(path: Path) -> SourcesConfig:
    return _validate(SourcesConfig, read_yaml(path, required=False), path)


def load_scoring(path: Path) -> ScoringConfig:
    return _validate(ScoringConfig, read_yaml(path, required=False), path)


def load_search_profiles(directory: Path) -> dict[str, SearchProfileConfig]:
    profiles: dict[str, SearchProfileConfig] = {}
    if not directory.is_dir():
        return profiles
    for path in sorted(directory.glob("*.yaml")):
        profile = _validate(SearchProfileConfig, read_yaml(path, required=True), path)
        if profile.name != path.stem:
            raise ConfigError(f"{path}: name {profile.name!r} must match the file name")
        profiles[profile.name] = profile
    return profiles


@dataclass(frozen=True, slots=True)
class ConfigBundle:
    root: Path
    settings: AppSettings
    sources: SourcesConfig
    scoring: ScoringConfig
    search_profiles: dict[str, SearchProfileConfig]

    def path(self, relative: Path) -> Path:
        return relative if relative.is_absolute() else self.root / relative


def load_config(root: Path) -> ConfigBundle:
    """Load every committed config file under `root` and cross-check references."""
    try:
        settings = load_settings(root / "config" / "settings.yaml")
    except ValidationError as exc:
        raise ConfigError(f"settings: {exc}") from None
    config_dir = settings.paths.config_dir
    config_dir = config_dir if config_dir.is_absolute() else root / config_dir
    sources = load_sources(config_dir / "sources.yaml")
    scoring = load_scoring(config_dir / "scoring.yaml")
    search_profiles = load_search_profiles(config_dir / "search_profiles")
    for sp in search_profiles.values():
        if sp.watchlist and sp.watchlist not in sources.watchlists:
            raise ConfigError(f"search profile {sp.name!r}: unknown watchlist {sp.watchlist!r}")
        for role in sp.roles:
            if role not in scoring.role_synonyms:
                raise ConfigError(
                    f"search profile {sp.name!r}: role {role!r} has no entry in "
                    "scoring.yaml role_synonyms"
                )
    return ConfigBundle(root, settings, sources, scoring, search_profiles)
