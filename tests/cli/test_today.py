"""The V0 vertical slice through the CLI, with a fake job source and a fictional candidate:

jobpilot today  -> jobs discovered, scored, shortlisted; a package prepared; the company
                   researched; a sourced founder chosen; an email drafted and gated;
                   one ranked list of what to do
show / approve  -> you approve; the application opens as a handoff, the email goes to
                   the outbox (nothing is submitted or sent for you)
done / reply    -> you record what happened; follow-ups and opt-outs are handled
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from jobpilot.cli import Deps, ExitCode, build_app
from jobpilot.domain.clock import FixedClock
from jobpilot.security.secrets import EnvSecretProvider
from jobpilot.sources.registry import SourceRegistry
from tests.cli.test_cli import write_project
from tests.conftest import T0
from tests.orchestrator.fakes import ScriptedSource, listing
from tests.prep.conftest import PROFILE

runner = CliRunner()

JOBS = [
    listing(
        1,
        "Forward Deployed Engineer",
        company="Voxa",
        description="Build voice AI agents with customers. Python, SQL. 0-1 years of experience.",
    ),
    listing(2, "Senior Staff Engineer", company="Voxa", description="10+ years."),
]
PEOPLE = {
    "companies": [
        {
            "name": "Voxa",
            "people": [
                {
                    "full_name": "Ravi Menon",
                    "role": "Co-founder & CEO",
                    "source_url": "https://voxa.example.com/team",
                    "email": "ravi@voxa.example.com",
                    "email_source_url": "https://voxa.example.com/contact",
                }
            ],
        }
    ]
}


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.clock = FixedClock(T0)
        write_project(root, {"alpha": {"enabled": True}})
        (root / "config" / "scoring.yaml").write_text(
            yaml.safe_dump(
                {
                    "role_synonyms": {
                        "software_engineer": ["software engineer", "forward deployed engineer"]
                    },
                    "skill_vocabulary": ["python", "sql"],
                    "blockers": {"disallowed_title_levels": ["senior", "staff"]},
                }
            ),
            encoding="utf-8",
        )
        data = root / "data"
        (data / "profile").mkdir(parents=True)
        (data / "outreach").mkdir()
        profile = PROFILE | {
            "preferences": {
                "roles": ["software_engineer"],
                "employment_types": ["FULL_TIME", "INTERNSHIP"],
                "locations": ["Bengaluru", "India", "Remote"],
                "remote": ["REMOTE", "HYBRID", "ONSITE"],
            }
        }
        (data / "profile" / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
        (data / "outreach" / "people.yaml").write_text(yaml.safe_dump(PEOPLE), encoding="utf-8")

    def invoke(self, *args: str) -> Any:
        def registry() -> SourceRegistry:
            reg = SourceRegistry()
            reg.register("alpha", lambda _s: ScriptedSource("alpha", JOBS))
            return reg

        deps = Deps(
            registry_factory=registry,
            secrets_factory=lambda _s: EnvSecretProvider({}),
            clock=self.clock,
            sleep=lambda _s: None,
            open_browser=False,
        )
        return runner.invoke(build_app(deps), ["--root", str(self.root), *args])


def refs(output: str, prefix: str) -> list[str]:
    return list(dict.fromkeys(re.findall(rf"\[({prefix}-[0-9A-Z]{{6}})\]", output)))


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def test_today_produces_one_ranked_plan(project: Project) -> None:
    result = project.invoke("today")
    out = result.output
    assert result.exit_code == ExitCode.OK, out
    assert "discovery swe: 2 found" in out
    assert "1 emails drafted" in out
    assert "Here are the" in out
    assert "Approve email to Ravi Menon (Co-founder & CEO)" in out
    assert "Review application package: Forward Deployed Engineer" in out
    assert "Senior Staff" not in out  # blocked jobs are not pursued
    assert refs(out, "A")
    assert refs(out, "E")
    # running it again does not duplicate work
    again = project.invoke("today", "--no-discover")
    assert again.exit_code == ExitCode.OK, again.output
    assert "0 emails drafted" in again.output
    assert refs(again.output, "E") == refs(out, "E")


def test_approve_email_goes_to_outbox_then_you_send_it(project: Project) -> None:
    [email] = refs(project.invoke("today").output, "E")
    shown = project.invoke("show", email)
    assert shown.exit_code == ExitCode.OK, shown.output
    assert "To: Ravi Menon <ravi@voxa.example.com>" in shown.output
    assert "quality" in shown.output
    assert "passes" in shown.output
    assert "https://jobs.example.invalid/voxa/1" in shown.output  # the cited source

    approved = project.invoke("approve", email)
    assert approved.exit_code == ExitCode.OK, approved.output
    assert "prepared:" in approved.output
    outbox = list((project.root / "data" / "outbox").glob("*.eml"))
    assert len(outbox) == 1
    assert "Send the approved email" in project.invoke("today", "--no-discover").output

    done = project.invoke("done", email)
    assert done.exit_code == ExitCode.OK, done.output
    assert project.invoke("done", email).exit_code == ExitCode.USAGE  # already sent

    reply = project.invoke("reply", email, "--text", "Please remove me from your list")
    assert "OPT_OUT" in reply.output


def test_follow_up_appears_when_due(project: Project) -> None:
    from datetime import timedelta

    [email] = refs(project.invoke("today").output, "E")
    project.invoke("approve", email)
    project.invoke("done", email)
    project.clock.advance(timedelta(days=3))
    out = project.invoke("today", "--no-discover").output
    assert "1 follow-ups due" in out
    assert "Approve follow-up to Ravi Menon" in out


def test_approve_application_opens_a_handoff_and_you_submit(project: Project) -> None:
    [app] = refs(project.invoke("today").output, "A")
    shown = project.invoke("show", app)
    assert "recommendation:" in shown.output
    assert "Q: Why are you interested in this role?" in shown.output

    approved = project.invoke("approve", app)
    assert approved.exit_code == ExitCode.OK, approved.output
    assert "handoff:" in approved.output
    assert "Finish submitting" in project.invoke("today", "--no-discover").output
    done = project.invoke("done", app)
    assert done.exit_code == ExitCode.OK, done.output
    assert "submitted" in done.output


def test_reject_and_unknown_refs(project: Project) -> None:
    out = project.invoke("today").output
    [email] = refs(out, "E")
    assert project.invoke("reject", email, "--reason", "not now").exit_code == ExitCode.OK
    assert "Approve email" not in project.invoke("queue").output
    assert project.invoke("show", "E-ZZZZZZ").exit_code == ExitCode.NOT_FOUND
