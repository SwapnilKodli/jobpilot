"""Source registry: which sources exist, which are enabled, and how they get a context.

Sources are registered by factory (``key -> callable(SourceSettings) -> JobSource``) so
that configuration, not code, decides what runs. The registry is also where least
privilege is applied: a context is built with credentials scoped to exactly the
manifest's ``required_secrets``.
"""

from __future__ import annotations

from collections.abc import Callable

from jobpilot.config.models import SourcesConfig, SourceSettings
from jobpilot.domain.clock import Clock
from jobpilot.domain.errors import ConfigError
from jobpilot.observability.logging import get_logger
from jobpilot.security.secrets import ScopedCredentials, SecretProvider
from jobpilot.sources.base import HttpClient, JobSource, Notify, SourceContext

SourceFactory = Callable[[SourceSettings], JobSource]


class SourceRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, SourceFactory] = {}

    def register(self, key: str, factory: SourceFactory) -> None:
        if key in self._factories:
            raise ValueError(f"source {key!r} is already registered")
        self._factories[key] = factory

    @property
    def keys(self) -> frozenset[str]:
        return frozenset(self._factories)

    def has(self, key: str) -> bool:
        return key in self._factories

    def create(self, key: str, settings: SourceSettings) -> JobSource:
        """Instantiate one source; its manifest key must match the registered key."""
        factory = self._factories.get(key)
        if factory is None:
            raise ConfigError(f"no implementation registered for source {key!r}")
        source = factory(settings)
        if source.manifest.key != key:
            raise ConfigError(f"factory for {key!r} built source {source.manifest.key!r}")
        return source

    def build_enabled(self, config: SourcesConfig) -> list[JobSource]:
        """Instantiate every enabled source. An enabled-but-unknown source is a config error."""
        sources: list[JobSource] = []
        for key, settings in sorted(config.sources.items()):
            if not settings.enabled:
                continue
            if key not in self._factories:
                raise ConfigError(
                    f"source {key!r} is enabled in sources.yaml but no implementation is registered"
                )
            sources.append(self.create(key, settings))
        return sources


def build_context(
    source: JobSource,
    *,
    run_id: str,
    http: HttpClient,
    secrets: SecretProvider,
    clock: Clock,
    notify: Notify | None = None,
) -> SourceContext:
    """A context carrying only what this source declared it needs."""
    manifest = source.manifest
    return SourceContext(
        run_id=run_id,
        http=http,
        credentials=ScopedCredentials(manifest.required_secrets, secrets),
        log=get_logger(f"jobpilot.sources.{manifest.key}").bind(source=manifest.key, run_id=run_id),
        clock=clock,
        **({"notify": notify} if notify is not None else {}),
    )
