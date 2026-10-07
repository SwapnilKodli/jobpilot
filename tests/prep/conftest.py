"""A fictional, fully-verified candidate used by preparation and outreach tests."""

from __future__ import annotations

from typing import Any

import pytest

from jobpilot.profile.models import CandidateProfile

V = {"source": "resume", "status": "verified"}

PROFILE: dict[str, Any] = {
    "identity": {
        "full_name": "Asha Rao",
        "email": "asha@example.com",
        "links": {"portfolio": "https://asha.example.com/"},
        "provenance": V,
    },
    "education": [
        {
            "id": "edu",
            "institution": "Example University",
            "degree": "B.Tech",
            "field_of_study": "Computer Science",
            "graduation_year": 2027,
            "graduation_is_expected": True,
            "provenance": V,
        }
    ],
    "experience": [
        {
            "id": "exp",
            "organization": "Acme Labs — Founder's Office",
            "role": "AI Product Engineer, Intern",
            "kind": "internship",
            "start": "2026-05",
            "provenance": V,
            "bullets": [
                {
                    "id": "exp.voice",
                    "text": "Built a compiler turning a plain-language brief into a deployable voice agent. 10 bots across 7 clients, 268,975 calls.",
                    "provenance": V,
                },
                {
                    "id": "exp.engine",
                    "text": "Architected an event-driven decision engine (Python, FastAPI, Postgres) with no human orchestration. 51 test suites gate every release.",
                    "provenance": V,
                    "claims": [
                        {
                            "id": "exp.engine.tests",
                            "value": "51 test suites",
                            "provenance": {"source": "resume", "status": "needs_confirmation"},
                        }
                    ],
                },
            ],
        }
    ],
    "projects": [
        {
            "id": "proj",
            "name": "Quant Platform",
            "provenance": V,
            "bullets": [
                {
                    "id": "proj.b1",
                    "text": "Built a research platform where point-in-time correctness is structurally enforced.",
                    "provenance": V,
                }
            ],
        }
    ],
    "skills": {"languages": ["Python", "SQL"], "provenance": V},
    "proof_points": [
        {
            "id": "pp.voice",
            "fact_id": "exp.voice",
            "text": "Built a compiler turning a plain-language brief into a deployable voice agent",
            "tags": ["voice ai", "agents", "llm"],
        },
        {
            "id": "pp.scale",
            "fact_id": "exp.voice",
            "text": "10 bots across 7 clients, 268,975 calls",
            "tags": ["voice ai", "scale"],
            "form": "detail",
        },
        {
            "id": "pp.engine",
            "fact_id": "exp.engine",
            "text": "Architected an event-driven decision engine (Python, FastAPI, Postgres) with no human orchestration",
            "tags": ["backend", "python", "automation", "forward deployed"],
        },
        {
            "id": "pp.quant",
            "fact_id": "proj.b1",
            "text": "Built a research platform where point-in-time correctness is structurally enforced",
            "tags": ["data", "systems"],
        },
    ],
}


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile.model_validate(PROFILE)
