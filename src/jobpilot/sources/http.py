"""The polite HTTP client every source uses.

One place enforces the rules, so no connector can forget them:

* identifying ``User-Agent`` (configured in settings.yaml);
* HTTPS only; redirects followed only to HTTPS, at most 5;
* per-host minimum interval between requests (the stricter of the source's rate limit
  and any robots.txt ``Crawl-delay``);
* robots.txt honoured when the source declares it (disallowed path -> SourceError);
* timeouts; response size cap;
* error classification: timeouts / connection errors / 429 / 5xx -> TransientSourceError
  (with ``Retry-After``); a login wall or CAPTCHA page -> HumanActionRequired (never
  bypassed); other 4xx -> SourceError (not retried).

No cookies are kept, no headers are spoofed, nothing is rotated.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.robotparser
from collections.abc import Callable, Mapping
from email.utils import parsedate_to_datetime
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from jobpilot.config.models import SourceSettings
from jobpilot.config.settings import HttpSettings
from jobpilot.domain.errors import HumanActionRequired, SourceError, TransientSourceError
from jobpilot.sources.base import SourceManifest

MAX_RESPONSE_BYTES: Final = 25 * 1024 * 1024
MAX_RETRY_AFTER_SECONDS: Final = 300.0
_TRANSIENT_STATUS: Final = frozenset({429, 500, 502, 503, 504})
_HUMAN_CHECK: Final = re.compile(
    r"(?i)captcha|cf-challenge|are you (a )?(human|robot)|verify you are human|"
    r"access denied.{0,40}bot|please (log|sign) ?in to continue"
)


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date), capped."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        seconds = float(value)
    else:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        seconds = when.timestamp() - (now if now is not None else time.time())
    return max(0.0, min(seconds, MAX_RETRY_AFTER_SECONDS))


class PoliteHttpClient:
    def __init__(
        self,
        *,
        user_agent: str,
        timeout_seconds: float,
        max_requests_per_second: float,
        respect_robots_txt: bool = True,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests_per_second <= 0:
            raise ValueError("max_requests_per_second must be positive")
        self._min_interval = 1.0 / max_requests_per_second
        self._respect_robots = respect_robots_txt
        self._max_bytes = max_response_bytes
        self._sleep = sleep
        self._monotonic = monotonic
        self._user_agent = user_agent
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._lock = threading.Lock()
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json, text/html;q=0.8"},
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            transport=transport,
        )

    # ------------------------------------------------------------------ public

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        body, _ = self._get(url, params)
        try:
            return json.loads(body)
        except ValueError:
            raise SourceError(f"invalid JSON from {_host(url)}") from None

    def get_text(self, url: str, params: Mapping[str, str] | None = None) -> str:
        body, _ = self._get(url, params)
        return body

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteHttpClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # --------------------------------------------------------------- internals

    def _get(self, url: str, params: Mapping[str, str] | None) -> tuple[str, httpx.Response]:
        for _hop in range(6):
            _require_https(url)
            if self._respect_robots and not self._allowed(url):
                raise SourceError(f"robots.txt disallows {urlsplit(url).path} on {_host(url)}")
            response, text = self._send(url, params)
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise SourceError(f"redirect without location from {_host(url)}")
                url = str(response.url.join(location))
                params = None  # already encoded in the redirect target
                continue
            self._classify(response, text)
            return text, response
        raise SourceError(f"too many redirects from {_host(url)}")

    def _send(self, url: str, params: Mapping[str, str] | None) -> tuple[httpx.Response, str]:
        """One GET with throttling and a size cap; returns the response and decoded body."""
        self._throttle(_host(url))
        try:
            with self._client.stream("GET", url, params=params) as response:
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > self._max_bytes:
                        raise SourceError(
                            f"response from {_host(url)} exceeds {self._max_bytes} bytes"
                        )
                    chunks.append(chunk)
                encoding = response.charset_encoding or "utf-8"
                return response, b"".join(chunks).decode(encoding, errors="replace")
        except httpx.TimeoutException:
            raise TransientSourceError(f"timeout contacting {_host(url)}") from None
        except httpx.TransportError as exc:
            raise TransientSourceError(
                f"connection error contacting {_host(url)}: {type(exc).__name__}"
            ) from None

    def _classify(self, response: httpx.Response, text: str) -> None:
        status = response.status_code
        host = response.url.host
        is_html = "html" in response.headers.get("content-type", "")
        if status in {401, 403, 429} and is_html and _HUMAN_CHECK.search(text[:20000]):
            raise HumanActionRequired(
                f"{host} returned a login/CAPTCHA/bot check (HTTP {status}); a person must "
                "handle it - JobPilot does not bypass such checks"
            )
        if status in _TRANSIENT_STATUS:
            raise TransientSourceError(
                f"HTTP {status} from {host}",
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        if status >= 400:
            raise SourceError(f"HTTP {status} from {host}{response.url.path}")

    def _throttle(self, host: str) -> None:
        with self._lock:
            interval = max(self._min_interval, self._crawl_delay(host))
            last = self._last_request.get(host)
            now = self._monotonic()
            if last is not None and now - last < interval:
                self._sleep(interval - (now - last))
            self._last_request[host] = self._monotonic()

    def _crawl_delay(self, host: str) -> float:
        parser = self._robots.get(host)
        if parser is None:
            return 0.0
        delay = parser.crawl_delay(self._user_agent)
        return float(delay) if delay else 0.0

    def _allowed(self, url: str) -> bool:
        host = _host(url)
        if host not in self._robots:
            self._robots[host] = self._fetch_robots(url)
        parser = self._robots[host]
        return True if parser is None else parser.can_fetch(self._user_agent, url)

    def _fetch_robots(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        """None means 'no robots rules apply' (missing or 4xx), per the robots standard.
        A 5xx or network failure is transient: we don't guess, we retry later."""
        parts = urlsplit(url)
        robots_url = f"https://{parts.netloc}/robots.txt"
        response, text = self._send(robots_url, None)
        if response.status_code >= 500:
            raise TransientSourceError(
                f"robots.txt unavailable on {parts.netloc} (HTTP {response.status_code})"
            )
        if response.status_code >= 300:  # missing, forbidden or redirected: no rules apply
            return None
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(text.splitlines())
        return parser


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


def _require_https(url: str) -> None:
    if urlsplit(url).scheme.lower() != "https":
        raise SourceError(f"refusing non-HTTPS URL for {_host(url) or url}")


def polite_http_factory(
    http: HttpSettings,
) -> Callable[[SourceManifest, SourceSettings], PoliteHttpClient]:
    """Build one client per source: the stricter of the global, per-source and manifest
    rate limits, and robots.txt checks when the source declares it respects them."""

    def build(manifest: SourceManifest, settings: SourceSettings) -> PoliteHttpClient:
        rps = min(
            manifest.max_requests_per_second,
            settings.max_requests_per_second or http.default_max_requests_per_second,
        )
        return PoliteHttpClient(
            user_agent=http.user_agent,
            timeout_seconds=http.timeout_seconds,
            max_requests_per_second=rps,
            respect_robots_txt=manifest.respects_robots_txt,
        )

    return build
