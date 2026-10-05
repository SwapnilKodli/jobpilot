from __future__ import annotations

import pytest

from jobpilot.pipeline.normalize import (
    canonicalize_url,
    extract_graduation_years,
    extract_levels,
    extract_requisition_id,
    extract_team,
    normalize_company_name,
    normalize_locations,
    normalize_skills,
    normalize_title,
    parse_experience_years,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Acme Technologies Pvt. Ltd.", "acme technologies"),
        ("Acme Technologies Private Limited", "acme technologies"),
        ("ACME, Inc.", "acme"),
        ("Foo & Bar LLC", "foo and bar"),
        ("Razorpay", "razorpay"),
        ("Co", "co"),  # never strip the whole name
    ],
)
def test_company_names(raw: str, expected: str) -> None:
    assert normalize_company_name(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Sr. Software Engineer", "senior software engineer"),
        ("SWE Intern", "software engineer intern"),
        ("Software Engineer II", "software engineer 2"),
        ("C++ / C# Developer", "c++ c# developer"),
        ("  Backend   Engineer, Payments ", "backend engineer payments"),
    ],
)
def test_titles(raw: str, expected: str) -> None:
    assert normalize_title(raw) == expected


@pytest.mark.parametrize(
    ("title", "levels"),
    [
        ("Software Engineer", set()),
        ("Senior Software Engineer", {"senior"}),
        ("Software Engineer Intern", {"intern"}),
        ("Graduate Software Engineer", {"new_grad"}),
        ("Software Engineer II", {"l2"}),
        ("Staff Engineer", {"staff"}),
    ],
)
def test_levels(title: str, levels: set[str]) -> None:
    assert extract_levels(normalize_title(title)) == levels


@pytest.mark.parametrize(
    ("title", "team"),
    [
        ("Software Engineer (Payments)", "payments"),
        ("Software Engineer - Search", "search"),
        ("Software Engineer, Backend", "backend"),
        ("Software Engineer", None),
    ],
)
def test_team(title: str, team: str | None) -> None:
    assert extract_team(title) == team


def test_requisition_ids() -> None:
    assert extract_requisition_id("Software Engineer (Req ID: R-12345)") == "R12345"
    assert extract_requisition_id("Data Engineer JR04567") == "JR04567"
    assert extract_requisition_id("Software Engineer") is None


@pytest.mark.parametrize(
    ("raw", "cities", "remote"),
    [
        ("Bangalore, Karnataka, India", {"bengaluru"}, False),
        ("Bengaluru / Remote", {"bengaluru"}, True),
        ("Remote - India", set(), True),
        ("Gurgaon or New Delhi", {"gurugram", "delhi"}, False),
        ("Hyderabad; Bangalore", {"hyderabad", "bengaluru"}, False),
        ("Bengaluru (Hybrid)", {"bengaluru"}, False),
        ("Hybrid - Pune, India", {"pune"}, False),
        ("Mumbai [On-site]", {"mumbai"}, False),
        (None, set(), False),
        ("", set(), False),
    ],
)
def test_locations(raw: str | None, cities: set[str], remote: bool) -> None:
    assert normalize_locations(raw) == (frozenset(cities), remote)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "HTTPS://www.Example.com/jobs/123/?utm_source=x&gh_src=abc#apply",
            "https://example.com/jobs/123",
        ),
        (
            "https://boards.greenhouse.io/acme/jobs/42?gh_jid=42&utm_medium=email",
            "https://boards.greenhouse.io/acme/jobs/42?gh_jid=42",
        ),
        (
            "http://jobs.lever.co/acme/abc-def?lever-source=LinkedIn",
            "https://jobs.lever.co/acme/abc-def",
        ),
        ("https://x.com/a?b=2&a=1", "https://x.com/a?a=1&b=2"),
        ("not a url", None),
        ("ftp://x.com/a", None),
        (None, None),
    ],
)
def test_canonical_urls(url: str | None, expected: str | None) -> None:
    assert canonicalize_url(url) == expected


def test_skills_alias_and_dedupe() -> None:
    aliases = {"js": "javascript", "postgres": "postgresql"}
    assert normalize_skills(["JS", "JavaScript", "Postgres ", "SQL", ""], aliases) == [
        "javascript",
        "postgresql",
        "sql",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3+ years of experience", (3.0, None)),
        ("2-4 years", (2.0, 4.0)),
        ("0 to 2 yrs", (0.0, 2.0)),
        ("Minimum 5 years in backend", (5.0, None)),
        ("at least 1 year", (1.0, None)),
        ("5 years of relevant work experience", (5.0, None)),
        ("Freshers welcome", (0.0, 0.0)),
        ("Great culture", (None, None)),
        (None, (None, None)),
    ],
)
def test_experience(text: str | None, expected: tuple[float | None, float | None]) -> None:
    assert parse_experience_years(text) == expected


@pytest.mark.parametrize(
    ("text", "years"),
    [
        ("Open to 2026/2027 batch students", {2026, 2027}),
        ("Class of 2027", {2027}),
        ("for students graduating in 2027", {2027}),
        ("2025 and 2026 graduates", {2025, 2026}),
        ("Founded in 2021, we build...", set()),
        (None, set()),
    ],
)
def test_graduation_years(text: str | None, years: set[int]) -> None:
    assert extract_graduation_years(text) == years
