"""The connectors JobPilot ships with. Adding a source = one connector module + one line here
+ an entry in config/sources.yaml."""

from __future__ import annotations

from jobpilot.sources.ats.ashby import AshbySource
from jobpilot.sources.ats.greenhouse import GreenhouseSource
from jobpilot.sources.ats.lever import LeverSource
from jobpilot.sources.registry import SourceRegistry


def default_registry() -> SourceRegistry:
    registry = SourceRegistry()
    registry.register("greenhouse", lambda _settings: GreenhouseSource())
    registry.register("lever", lambda _settings: LeverSource())
    registry.register("ashby", lambda _settings: AshbySource())
    return registry
