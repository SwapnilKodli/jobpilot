"""PoliteHttpClient against an in-memory transport (no network)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from jobpilot.domain.errors import HumanActionRequired, SourceError, TransientSourceError
from jobpilot.sources.http import PoliteHttpClient, parse_retry_after

UA = "JobPilot/0.1 (test)"


class Clock:
    def __init__(self) -> None:
        self.t = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 3))
        self.t += seconds


def make(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    rps: float = 1.0,
    robots: bool = True,
    max_bytes: int = 1_000_000,
) -> tuple[PoliteHttpClient, Clock, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    clock = Clock()

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = PoliteHttpClient(
        user_agent=UA,
        timeout_seconds=5,
        max_requests_per_second=rps,
        respect_robots_txt=robots,
        max_response_bytes=max_bytes,
        transport=httpx.MockTransport(recording),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return client, clock, seen


def robots_then(
    body: str, robots: str | None = "User-agent: *\nAllow: /\n", status: int = 200
) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            if robots is None:
                return httpx.Response(404)
            return httpx.Response(200, text=robots)
        return httpx.Response(status, text=body, headers={"content-type": "application/json"})

    return handler


def test_json_and_identifying_user_agent() -> None:
    client, _, seen = make(robots_then('{"jobs": [1, 2]}'))
    assert client.get_json("https://api.example.test/jobs", {"q": "x"}) == {"jobs": [1, 2]}
    assert all(r.headers["user-agent"] == UA for r in seen)
    assert "cookie" not in seen[-1].headers
    assert seen[-1].url.params["q"] == "x"


def test_https_only() -> None:
    client, _, seen = make(robots_then("{}"))
    with pytest.raises(SourceError, match="non-HTTPS"):
        client.get_json("http://api.example.test/jobs")
    assert seen == []


def test_robots_disallow_is_respected() -> None:
    client, _, seen = make(robots_then("{}", robots="User-agent: *\nDisallow: /private/\n"))
    with pytest.raises(SourceError, match=r"robots.txt disallows"):
        client.get_json("https://api.example.test/private/jobs")
    assert [r.url.path for r in seen] == ["/robots.txt"]
    assert client.get_json("https://api.example.test/public") == {}


def test_missing_robots_means_no_rules_and_is_fetched_once() -> None:
    client, _, seen = make(robots_then("{}", robots=None))
    client.get_json("https://api.example.test/a")
    client.get_json("https://api.example.test/b")
    assert [r.url.path for r in seen] == ["/robots.txt", "/a", "/b"]


def test_robots_server_error_is_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503) if request.url.path == "/robots.txt" else httpx.Response(200)

    client, _, _ = make(handler)
    with pytest.raises(TransientSourceError):
        client.get_json("https://api.example.test/a")


def test_robots_can_be_skipped_when_source_declares_api_only() -> None:
    client, _, seen = make(robots_then("{}"), robots=False)
    client.get_json("https://api.example.test/a")
    assert [r.url.path for r in seen] == ["/a"]


def test_rate_limit_and_crawl_delay() -> None:
    client, clock, _ = make(robots_then("{}", robots=None), rps=2)
    for _ in range(3):
        client.get_json("https://api.example.test/a")
    assert clock.sleeps == [0.5, 0.5, 0.5]  # robots.txt fetch is request 1 of 4
    slow, slow_clock, _ = make(robots_then("{}", robots="User-agent: *\nCrawl-delay: 3\n"), rps=2)
    slow.get_json("https://api.example.test/a")
    slow.get_json("https://api.example.test/b")
    assert slow_clock.sleeps[-1] == 3.0  # the stricter of rate limit and Crawl-delay


@pytest.mark.parametrize(
    ("status", "headers", "body", "error", "retry_after"),
    [
        (429, {"retry-after": "7"}, "{}", TransientSourceError, 7.0),
        (503, {}, "{}", TransientSourceError, None),
        (500, {}, "{}", TransientSourceError, None),
        (404, {}, "{}", SourceError, None),
        (403, {"content-type": "application/json"}, '{"error":"forbidden"}', SourceError, None),
        (
            403,
            {"content-type": "text/html"},
            "<html>Please complete the CAPTCHA to continue</html>",
            HumanActionRequired,
            None,
        ),
        (
            429,
            {"content-type": "text/html; charset=utf-8"},
            "<p>Verify you are human</p>",
            HumanActionRequired,
            None,
        ),
    ],
)
def test_error_classification(
    status: int,
    headers: dict[str, str],
    body: str,
    error: type[Exception],
    retry_after: float | None,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(status, text=body, headers=headers)

    client, _, _ = make(handler)
    with pytest.raises(error) as info:
        client.get_json("https://api.example.test/jobs")
    assert type(info.value) is error
    if error is TransientSourceError:
        assert info.value.retryable  # type: ignore[attr-defined]
        assert info.value.retry_after == retry_after  # type: ignore[attr-defined]
    elif error is SourceError:
        assert not info.value.retryable  # type: ignore[attr-defined]


def test_timeouts_and_connection_errors_are_transient() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    for handler in (timeout, refused):
        client, _, _ = make(handler, robots=False)
        with pytest.raises(TransientSourceError):
            client.get_json("https://api.example.test/a")


def test_response_size_cap() -> None:
    client, _, _ = make(robots_then("x" * 5000, robots=None), max_bytes=1000)
    with pytest.raises(SourceError, match="exceeds"):
        client.get_text("https://api.example.test/big")


def test_redirects_followed_only_to_https() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://api.example.test/new"})
        if request.url.path == "/insecure":
            return httpx.Response(302, headers={"location": "http://api.example.test/new"})
        return httpx.Response(200, json={"ok": True})

    client, _, _ = make(handler)
    assert client.get_json("https://api.example.test/old") == {"ok": True}
    with pytest.raises(SourceError, match="non-HTTPS"):
        client.get_json("https://api.example.test/insecure")


def test_invalid_json() -> None:
    client, _, _ = make(robots_then("<html>not json</html>", robots=None))
    with pytest.raises(SourceError, match="invalid JSON"):
        client.get_json("https://api.example.test/a")


def test_parse_retry_after() -> None:
    assert parse_retry_after("12") == 12
    assert parse_retry_after("99999") == 300  # capped
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", now=1445412470.0) == 10
    assert parse_retry_after("soon") is None
    assert parse_retry_after(None) is None
