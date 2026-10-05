"""Test data builders. Fictional data only."""

from __future__ import annotations

from typing import Any

from jobpilot.domain.jobs import JobDraft


def make_draft(**overrides: Any) -> JobDraft:
    data: dict[str, Any] = {
        "source": "greenhouse",
        "source_job_id": "1001",
        "company": "Acme",
        "title": "Software Engineer",
        "job_url": "https://boards.greenhouse.io/acme/jobs/1001",
        "location": "Bengaluru, India",
    }
    data.update(overrides)
    return JobDraft.model_validate(data)
