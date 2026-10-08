"""Outreach fixtures: the fictional candidate from tests/prep plus a fictional company."""

from __future__ import annotations

from datetime import datetime

import pytest

from jobpilot.outreach.config import OutreachConfig, QualityConfig
from jobpilot.outreach.people import PersonIn
from jobpilot.outreach.research import CompanyResearchIn, EvidenceIn
from jobpilot.profile.models import CandidateProfile
from prep.conftest import PROFILE
from tests.conftest import T0

FOUNDER = PersonIn(
    full_name="Ravi Menon",
    role="Co-founder & CEO",
    source_url="https://voxa.example.com/team",
    email="ravi@voxa.example.com",
    email_source_url="https://voxa.example.com/contact",
)
RECRUITER = PersonIn(
    full_name="Priya Shah",
    role="Recruiter",
    source_url="https://voxa.example.com/team",
    email="priya@voxa.example.com",
    email_source_url="https://voxa.example.com/careers",
)


def evidence(kind: str = "hiring", at: datetime = T0, **kw: str) -> EvidenceIn:
    defaults = {
        "hiring": (
            "Voxa is hiring a Forward Deployed Engineer (Bengaluru)",
            "https://jobs.example.com/voxa/1",
        ),
        "product": ("Voxa builds voice AI agents for sales teams", "https://voxa.example.com/"),
    }[kind]
    return EvidenceIn.model_validate(
        {
            "kind": kind,
            "text": kw.get("text", defaults[0]),
            "source_url": kw.get("source_url", defaults[1]),
            "source": "manual",
            "observed_at": at,
        }
    )


VOXA = CompanyResearchIn(
    name="Voxa",
    website="https://voxa.example.com/",
    tags=("startup", "voice ai"),
    product="Voice AI agents for sales teams",
    evidence=(evidence("hiring"), evidence("product")),
)


class People:
    def __init__(self, mapping: dict[str, list[PersonIn]] | None = None) -> None:
        self.mapping = mapping if mapping is not None else {"Voxa": [RECRUITER, FOUNDER]}

    def people_for(self, company: str) -> list[PersonIn]:
        return list(self.mapping.get(company, []))


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile.model_validate(PROFILE)


@pytest.fixture
def config() -> OutreachConfig:
    return OutreachConfig(
        quality=QualityConfig(
            banned_phrases=("hope this email finds you well", "touch base"),
            spam_phrases=("free", "guaranteed"),
            allowed_acronyms=("AI", "FDE", "CEO", "LLM", "API"),
        )
    )
