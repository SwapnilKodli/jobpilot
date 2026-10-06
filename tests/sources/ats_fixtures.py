"""Synthetic payloads with the exact field layout observed from the live APIs on
2026-10-06, but fictional companies and text (real postings are third-party content)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jobpilot.domain.errors import SourceError

GREENHOUSE_BOARD: dict[str, Any] = {
    "jobs": [
        {
            "absolute_url": "https://example-co.test/careers?gh_jid=5001",
            "data_compliance": [{"type": "gdpr", "requires_consent": False}],
            "education": "education_optional",
            "internal_job_id": 9001,
            "location": {"name": "Bengaluru, India"},
            "metadata": None,
            "id": 5001,
            "updated_at": "2026-10-01T10:00:00-04:00",
            "requisition_id": "R-1234",
            "title": "Forward Deployed Engineer",
            "company_name": "Example Co Job Board",  # board display name, not the company
            "first_published": "2026-09-28T09:00:00-04:00",
            "language": "en",
            "content": (
                "&lt;h2&gt;About the role&lt;/h2&gt;&lt;p&gt;Work with customers.&lt;/p&gt;"
                "&lt;ul&gt;&lt;li&gt;Python and SQL&lt;/li&gt;&lt;li&gt;0-1 years of "
                "experience&lt;/li&gt;&lt;/ul&gt;"
            ),
            "departments": [{"id": 1, "name": "Engineering", "child_ids": [], "parent_id": None}],
            "offices": [
                {"id": 2, "name": "Bengaluru", "location": None, "child_ids": [], "parent_id": None}
            ],
        },
        {
            "absolute_url": "https://example-co.test/careers?gh_jid=5002",
            "id": 5002,
            "title": "Account Executive",
            "requisition_id": "See Opening ID",
            "location": {"name": "New York"},
            "updated_at": "2026-09-01T10:00:00Z",
            "content": "&lt;p&gt;Sell things.&lt;/p&gt;",
        },
        {"title": "Broken entry without id"},
    ],
    "meta": {"total": 3},
}

LEVER_BOARD: list[dict[str, Any]] = [
    {
        "id": "aaaa-1111",
        "text": "Software Engineer Intern",
        "categories": {
            "commitment": "Trainee",
            "department": "Engineering",
            "location": "Bangalore, Karnataka",
            "team": "Platform",
            "allLocations": ["Bangalore, Karnataka"],
        },
        "country": "IN",
        "workplaceType": "hybrid",
        "createdAt": 1790000000000,
        "descriptionPlain": "Join our platform team.",
        "lists": [
            {"text": "What you will need", "content": "<li>Python</li><li>2027 batch</li>"},
        ],
        "additionalPlain": "We value curiosity.",
        "hostedUrl": "https://jobs.lever.co/exampleco/aaaa-1111",
        "applyUrl": "https://jobs.lever.co/exampleco/aaaa-1111/apply",
        "salaryRange": {
            "currency": "INR",
            "interval": "per-month-salary",
            "min": 40000,
            "max": 60000,
        },
    },
    {
        "id": "bbbb-2222",
        "text": "Software Engineer",
        "categories": {"commitment": "Full Time Employee", "location": "Remote"},
        "workplaceType": "remote",
        "createdAt": 1790000000000,
        "descriptionPlain": "Build things.",
        "hostedUrl": "https://jobs.lever.co/exampleco/bbbb-2222",
        "applyUrl": "https://jobs.lever.co/exampleco/bbbb-2222/apply",
    },
]

ASHBY_BOARD: dict[str, Any] = {
    "apiVersion": "1",
    "jobs": [
        {
            "id": "c3c3-0001",
            "title": "Product Engineer",
            "department": "Engineering",
            "team": "Product",
            "employmentType": "FullTime",
            "location": "Bengaluru",
            "secondaryLocations": [{"location": "Remote - India", "address": {}}],
            "publishedAt": "2026-09-30T08:00:00.000+00:00",
            "isListed": True,
            "isRemote": False,
            "workplaceType": "Hybrid",
            "jobUrl": "https://jobs.ashbyhq.com/exampleco/c3c3-0001",
            "applyUrl": "https://jobs.ashbyhq.com/exampleco/c3c3-0001/application",
            "descriptionHtml": "<p>Build product with Python and React.</p>",
            "descriptionPlain": "Build product with Python and React.",
            "compensation": {
                "summaryComponents": [
                    {
                        "compensationType": "Salary",
                        "interval": "1 YEAR",
                        "currencyCode": "INR",
                        "minValue": 1800000,
                        "maxValue": 2600000,
                    },
                    {"compensationType": "EquityPercentage", "interval": "NONE"},
                ]
            },
        },
        {
            "id": "c3c3-0002",
            "title": "Product Engineer (Unlisted)",
            "isListed": False,
            "jobUrl": "https://jobs.ashbyhq.com/exampleco/c3c3-0002",
        },
        {
            "id": "c3c3-0003",
            "title": "ML Engineer Intern",
            "employmentType": "Intern",
            "location": "Remote",
            "isListed": True,
            "isRemote": True,
            "jobUrl": "https://jobs.ashbyhq.com/exampleco/c3c3-0003",
            "descriptionHtml": "<ul><li>PyTorch</li></ul>",
            "publishedAt": "2026-10-02T08:00:00Z",
        },
    ],
}


class RouterHttp:
    """Serves canned responses by URL (exact, without query); an Exception value is raised."""

    def __init__(self, routes: Mapping[str, Any]) -> None:
        self.routes = dict(routes)
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        self.calls.append((url, dict(params or {})))
        if url not in self.routes:
            raise SourceError(f"HTTP 404 from {url}")
        value = self.routes[url]
        if isinstance(value, Exception):
            raise value
        return value

    def get_text(self, url: str, params: Mapping[str, str] | None = None) -> str:
        raise NotImplementedError
