"""Application settings: ``config/settings.yaml`` overridden by ``JOBPILOT_*`` env vars.

Contains no secrets. Secret *names* (e.g. ``anthropic/api_key``) may appear here;
values never do — they live in keyring.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from jobpilot.security.secrets import validate_secret_name


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PathSettings(_Section):
    data_dir: Path = Path("data")
    config_dir: Path = Path("config")
    profile: Path = Path("data/profile/profile.yaml")
    resumes_index: Path = Path("data/resumes/resumes.yaml")


class DatabaseSettings(_Section):
    path: Path = Path("data/jobpilot.db")
    echo: bool = False


class LoggingSettings(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    file: Path | None = Path("data/logs/jobpilot.jsonl")
    console: bool = True


class DashboardSettings(_Section):
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, v: str) -> str:
        # The dashboard can approve applications; it must never listen on a network interface.
        if v == "localhost":
            return v
        try:
            if ipaddress.ip_address(v).is_loopback:
                return v
        except ValueError:
            pass
        raise ValueError("dashboard host must be a loopback address (127.0.0.1, ::1, localhost)")


class HttpSettings(_Section):
    user_agent: str = "JobPilot/0.1 (personal job search assistant)"
    timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    default_max_requests_per_second: float = Field(default=1.0, gt=0, le=2)


class LLMSettings(_Section):
    """Optional. JobPilot runs fully without an LLM; these features fall back to templates."""

    enabled: bool = False
    provider: Literal["none", "anthropic"] = "none"
    extraction_model: str | None = None
    writing_model: str | None = None
    api_key_secret: str = "anthropic/api_key"  # noqa: S105 - a keyring name, not a value
    monthly_token_budget: int = Field(default=0, ge=0)

    @field_validator("api_key_secret")
    @classmethod
    def _secret_name(cls, v: str) -> str:
        return validate_secret_name(v)

    @model_validator(mode="after")
    def _enabled_needs_provider(self) -> Self:
        if self.enabled and (self.provider == "none" or not self.writing_model):
            raise ValueError("llm.enabled requires a provider and a writing_model")
        return self


class SecretsSettings(_Section):
    keyring_service: str = "jobpilot"
    allow_env_fallback: bool = True


class DedupeSettings(_Section):
    """Fuzzy title similarity (0-100, rapidfuzz token_sort_ratio). Fuzzy matching is a
    secondary signal: it only applies after hard conflicts (level, team, employment type,
    location, requisition id) have been ruled out."""

    fuzzy_duplicate_threshold: float = Field(default=95.0, gt=0, le=100)
    fuzzy_possible_threshold: float = Field(default=85.0, gt=0, le=100)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.fuzzy_possible_threshold >= self.fuzzy_duplicate_threshold:
            raise ValueError("fuzzy_possible_threshold must be below fuzzy_duplicate_threshold")
        return self


class RetrySettings(_Section):
    """Retries apply only to errors a source marks retryable (timeouts, HTTP 429/5xx).
    A login wall/CAPTCHA (HumanActionRequired) is never retried."""

    max_attempts: int = Field(default=3, ge=1, le=10)
    backoff_seconds: float = Field(default=2.0, ge=0, le=300)
    backoff_multiplier: float = Field(default=2.0, ge=1, le=10)
    max_backoff_seconds: float = Field(default=60.0, ge=0, le=3600)
    retry_on_timeout: bool = False

    def delay_before(self, attempt: int) -> float:
        """Seconds to wait before `attempt` (2, 3, ...)."""
        if attempt <= 1:
            return 0.0
        delay = self.backoff_seconds * self.backoff_multiplier ** (attempt - 2)
        return float(min(delay, self.max_backoff_seconds))


class OrchestratorSettings(_Section):
    source_timeout_seconds: float = Field(default=300.0, gt=0, le=3600)
    max_results_per_source: int = Field(default=500, ge=1, le=100_000)
    retry: RetrySettings = RetrySettings()


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="JOBPILOT_",
        env_nested_delimiter="__",
        extra="forbid",
        frozen=True,
        yaml_file="config/settings.yaml",
        yaml_file_encoding="utf-8",
    )

    paths: PathSettings = PathSettings()
    database: DatabaseSettings = DatabaseSettings()
    logging: LoggingSettings = LoggingSettings()
    dashboard: DashboardSettings = DashboardSettings()
    http: HttpSettings = HttpSettings()
    llm: LLMSettings = LLMSettings()
    secrets: SecretsSettings = SecretsSettings()
    dedupe: DedupeSettings = DedupeSettings()
    orchestrator: OrchestratorSettings = OrchestratorSettings()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Precedence: explicit kwargs > JOBPILOT_* env > settings.yaml > defaults.
        return (init_settings, env_settings, YamlConfigSettingsSource(settings_cls))


def load_settings(yaml_path: Path | None = None) -> AppSettings:
    """Load settings from `yaml_path` (default ``config/settings.yaml``) plus env overrides."""
    if yaml_path is None:
        return AppSettings()
    bound = type(
        "BoundAppSettings",
        (AppSettings,),
        {"model_config": {**AppSettings.model_config, "yaml_file": str(yaml_path)}},
    )
    settings: AppSettings = bound()
    return settings
