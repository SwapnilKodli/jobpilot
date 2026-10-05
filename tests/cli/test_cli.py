"""CLI behaviour and exit codes, against a temporary project directory."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from jobpilot.cli import Deps, ExitCode, build_app
from jobpilot.domain.clock import FixedClock
from jobpilot.domain.errors import SourceError, TransientSourceError
from jobpilot.security.secrets import EnvSecretProvider, KeyringSecretProvider
from jobpilot.sources.registry import SourceRegistry
from tests.conftest import T0
from tests.orchestrator.fakes import ScriptedSource, listing
from tests.security.test_secrets import FakeKeyring

runner = CliRunner()

JOBS = [
    listing(1, "Software Engineer", description="Python, SQL. 0-1 years of experience."),
    listing(2, "Software Engineer Intern", company="Beta", description="Python"),
]


def write_project(
    root: Path, sources: dict[str, dict[str, Any]], profiles: list[str] | None = None
) -> None:
    cfg = root / "config"
    (cfg / "search_profiles").mkdir(parents=True)
    (cfg / "settings.yaml").write_text(
        yaml.safe_dump({"logging": {"file": "data/logs/jobpilot.jsonl", "console": False}}),
        encoding="utf-8",
    )
    (cfg / "sources.yaml").write_text(yaml.safe_dump({"sources": sources}), encoding="utf-8")
    (cfg / "scoring.yaml").write_text(
        yaml.safe_dump({"role_synonyms": {"software_engineer": ["software engineer"]}}),
        encoding="utf-8",
    )
    for name in profiles or ["swe"]:
        (cfg / "search_profiles" / f"{name}.yaml").write_text(
            yaml.safe_dump(
                {"name": name, "roles": ["software_engineer"], "selection": {"min_score": 0}}
            ),
            encoding="utf-8",
        )


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.sources: dict[str, Callable[[], Any]] = {}
        self.keyring = FakeKeyring()
        self.environ: dict[str, str] = {}

    def add(self, key: str, make: Callable[[], Any]) -> None:
        self.sources[key] = make

    def invoke(self, *args: str, input: str | None = None) -> Any:
        def registry() -> SourceRegistry:
            reg = SourceRegistry()
            for key, make in self.sources.items():
                reg.register(key, lambda _s, mk=make: mk())
            return reg

        deps = Deps(
            registry_factory=registry,
            secrets_factory=lambda _s: EnvSecretProvider(self.environ),
            keyring_factory=lambda s: KeyringSecretProvider(
                s.secrets.keyring_service, backend=self.keyring
            ),
            clock=FixedClock(T0),
            sleep=lambda _s: None,
        )
        return runner.invoke(build_app(deps), ["--root", str(self.root), *args], input=input)

    @property
    def db(self) -> Path:
        return self.root / "data" / "jobpilot.db"


@pytest.fixture
def project(tmp_path: Path) -> Project:
    p = Project(tmp_path)
    write_project(tmp_path, {"alpha": {"enabled": True}, "beta": {"enabled": True}})
    p.add("alpha", lambda: ScriptedSource("alpha", JOBS))
    p.add("beta", lambda: ScriptedSource("beta", [listing(9, company="Delta")]))
    return p


def test_help_lists_commands(project: Project) -> None:
    result = project.invoke("--help")
    assert result.exit_code == 0
    for cmd in ("run", "runs", "secrets"):
        assert cmd in result.output
    assert project.invoke("run", "--help").exit_code == 0
    assert "--dry-run" in project.invoke("run", "--help").output


def test_run_success(project: Project) -> None:
    result = project.invoke("run")
    assert result.exit_code == ExitCode.OK, result.output
    out = result.output
    for expected in ("JobPilot Run", "Sources:", "Alpha", "Pipeline:", "Discovered", "New",
                     "Selected", "Run status: SUCCESS", "Duration:"):  # fmt: skip
        assert expected in out, expected
    assert project.db.is_file()
    assert (project.root / "data" / "logs" / "jobpilot.jsonl").is_file()


def test_run_partial_and_failed_exit_codes(project: Project) -> None:
    project.add("beta", lambda: ScriptedSource("beta", [], failures=[SourceError("down")]))
    partial = project.invoke("run")
    assert partial.exit_code == ExitCode.PARTIAL
    assert "Run status: PARTIAL" in partial.output

    project.add(
        "alpha", lambda: ScriptedSource("alpha", [], failures=[TransientSourceError("503")] * 9)
    )
    failed = project.invoke("run")
    assert failed.exit_code == ExitCode.RUN_FAILED
    assert "Run status: FAILED" in failed.output


def test_unknown_profile_and_bad_config(project: Project) -> None:
    result = project.invoke("run", "--profile", "nope")
    assert result.exit_code == ExitCode.CONFIG
    assert "unknown search profile" in result.output
    (project.root / "config" / "scoring.yaml").write_text(
        "weights: {role_fit: -1}\n", encoding="utf-8"
    )
    assert project.invoke("run").exit_code == ExitCode.CONFIG


def test_invalid_candidate_profile_is_config_error(project: Project) -> None:
    profile = project.root / "data" / "profile" / "profile.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text("invented_field: true\n", encoding="utf-8")
    result = project.invoke("run")
    assert result.exit_code == ExitCode.CONFIG
    assert "invented_field" in result.output


def test_multiple_profiles(tmp_path: Path) -> None:
    project = Project(tmp_path)
    write_project(tmp_path, {"alpha": {"enabled": True}}, profiles=["a-search", "b-search"])
    project.add("alpha", lambda: ScriptedSource("alpha", JOBS))
    result = project.invoke("run", "--json")
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert [r["search_profile"] for r in payload] == ["a-search", "b-search"]
    only = json.loads(project.invoke("run", "-p", "b-search", "--json").output)
    assert [r["search_profile"] for r in only] == ["b-search"]


def test_dry_run_without_database_creates_nothing(project: Project) -> None:
    result = project.invoke("run", "--dry-run")
    assert result.exit_code == ExitCode.OK, result.output
    assert "[DRY RUN - nothing saved]" in result.output
    assert not project.db.exists()


def test_dry_run_leaves_existing_database_byte_identical(project: Project) -> None:
    assert project.invoke("run").exit_code == 0
    before = hashlib.sha256(project.db.read_bytes()).hexdigest()
    project.add(
        "beta",
        lambda: ScriptedSource("beta", [listing(9, company="Delta"), listing(10, company="Eps")]),
    )
    dry = project.invoke("run", "--dry-run", "--json")
    assert dry.exit_code == 0
    metrics = json.loads(dry.output)[0]["metrics"]
    assert (metrics["new_jobs"], metrics["previously_seen"]) == (1, 3)  # computed against real data
    assert hashlib.sha256(project.db.read_bytes()).hexdigest() == before
    listed = project.invoke("runs", "--json")
    assert len(json.loads(listed.output)) == 1  # the dry run left no run record


def test_json_output_is_structured(project: Project) -> None:
    result = project.invoke("run", "--json")
    payload = json.loads(result.output)[0]
    assert payload["status"] == "SUCCEEDED"
    assert payload["metrics"]["listings_discovered"] == 3
    assert {s["source"] for s in payload["metrics"]["per_source"]} == {"alpha", "beta"}


def test_runs_list_and_detail(project: Project) -> None:
    assert "No runs recorded yet" in project.invoke("runs").output
    run = json.loads(project.invoke("run", "--json").output)[0]
    listing_out = project.invoke("runs")
    assert listing_out.exit_code == 0
    assert run["run_id"] in listing_out.output
    assert "SUCCEEDED" in listing_out.output

    detail = project.invoke("runs", run["run_id"][:10])  # unique prefix
    assert detail.exit_code == 0
    assert "JobPilot Run" in detail.output
    assert run["run_id"] in detail.output
    detail_json = json.loads(project.invoke("runs", run["run_id"], "--json").output)
    assert detail_json["metrics"] == run["metrics"]
    assert [s["job_id"] for s in detail_json["selected"]] == [s["job_id"] for s in run["selected"]]


def test_runs_detail_shows_problems(project: Project) -> None:
    project.add(
        "beta", lambda: ScriptedSource("beta", [], failures=[SourceError("schema changed")])
    )
    run = json.loads(project.invoke("run", "--json").output)[0]
    detail = project.invoke("runs", run["run_id"])
    assert "Warnings and errors:" in detail.output
    assert "schema changed" in detail.output


def test_runs_not_found(project: Project) -> None:
    assert project.invoke("runs", "01ABCDEFGH").exit_code == ExitCode.NOT_FOUND
    project.invoke("run")
    assert project.invoke("runs", "ZZZZZZZZ").exit_code == ExitCode.NOT_FOUND
    assert project.invoke("runs", "01").exit_code == ExitCode.NOT_FOUND  # prefix too short


def test_secrets_set_and_check(project: Project) -> None:
    result = project.invoke(
        "secrets", "set", "adzuna/app_key", input="s3cret-value-99\ns3cret-value-99\n"
    )
    assert result.exit_code == 0, result.output
    assert "s3cret-value-99" not in result.output.replace("Value for", "")  # hidden prompt
    assert project.keyring.store == {("jobpilot", "adzuna/app_key"): "s3cret-value-99"}
    ok = project.invoke("secrets", "check", "adzuna/app_key")
    assert ok.exit_code == 0
    assert "configured" in ok.output
    assert "s3cret-value-99" not in ok.output
    missing = project.invoke("secrets", "check", "adzuna/app_id")
    assert missing.exit_code == ExitCode.NOT_FOUND


def test_secrets_reject_bad_names_and_mismatch(project: Project) -> None:
    assert (
        project.invoke("secrets", "set", "Not A Name", input="x\nx\n").exit_code == ExitCode.USAGE
    )
    mismatch = project.invoke("secrets", "set", "adzuna/app_key", input="aaaa\nbbbb\naaaa\naaaa\n")
    assert mismatch.exit_code == 0  # typer re-prompts until both entries match
    assert project.keyring.store[("jobpilot", "adzuna/app_key")] == "aaaa"


def test_secret_values_never_printed_by_run(project: Project) -> None:
    secret = "sk-live-NEVERPRINT-987654"
    project.environ = {"JOBPILOT_SECRET__LEAKY__API_KEY": secret}

    class Leaky(ScriptedSource):
        def discover(self, query: Any, ctx: Any) -> Any:
            raise SourceError(f"401 for api_key={ctx.credentials.get('leaky/api_key')}")

    write_project_sources = {"leaky": {"enabled": True}}
    (project.root / "config" / "sources.yaml").write_text(
        yaml.safe_dump({"sources": write_project_sources}), encoding="utf-8"
    )
    project.add("leaky", lambda: Leaky("leaky", [], secret="leaky/api_key"))
    for args in (("run",), ("run", "--json"), ("runs",)):
        out = project.invoke(*args).output
        assert secret not in out
    run_id = json.loads(project.invoke("runs", "--json").output)[0]["run_id"]
    assert secret not in project.invoke("runs", run_id).output
    assert secret not in (project.root / "data" / "logs" / "jobpilot.jsonl").read_text(
        encoding="utf-8"
    )
