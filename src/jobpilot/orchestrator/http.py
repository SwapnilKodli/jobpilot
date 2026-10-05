"""HTTP client placeholder until the polite client lands with the first real connector.

Phase 5 replaces this with an httpx-based client that enforces the identifying
User-Agent, per-source rate limit, robots.txt, timeouts and backoff in one place.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jobpilot.config.models import SourceSettings
from jobpilot.domain.errors import SourceError
from jobpilot.sources.base import HttpClient, SourceManifest


class NoHttpClient:
    """Refuses every request, clearly. Sources that need HTTP fail with a config error."""

    def __init__(self, source: str) -> None:
        self._source = source

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        raise SourceError(f"{self._source}: no HTTP client is configured yet (arrives in Phase 5)")

    def get_text(self, url: str, params: Mapping[str, str] | None = None) -> str:
        raise SourceError(f"{self._source}: no HTTP client is configured yet (arrives in Phase 5)")


def no_http(manifest: SourceManifest, _settings: SourceSettings) -> HttpClient:
    return NoHttpClient(manifest.key)
