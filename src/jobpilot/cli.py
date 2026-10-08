"""`jobpilot` command-line interface.

Exit codes:
    0  success
    1  run failed (every source that ran failed, or the run itself errored)
    2  usage error (bad arguments, invalid secret name)
    3  partial success (some sources failed; others' results were kept)
    4  configuration error (invalid YAML/profile, unknown search profile)
    5  not found (no such run, secret not configured)
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from jobpilot.config.loader import ConfigBundle, load_config
from jobpilot.config.settings import AppSettings, load_settings
from jobpilot.domain.clock import Clock
from jobpilot.domain.enums import RunStatus
from jobpilot.domain.errors import ConfigError, NotFoundError, SecretBackendError
from jobpilot.observability.logging import configure_logging
from jobpilot.orchestrator.history import list_runs, load_run, resolve_run_id
from jobpilot.orchestrator.manager import HttpFactory, Manager, RunResult
from jobpilot.orchestrator.summary import can_encode, format_duration, render_run
from jobpilot.security.secrets import (
    ChainSecretProvider,
    EnvSecretProvider,
    KeyringSecretProvider,
    SecretProvider,
    env_var_for,
    validate_secret_name,
)
from jobpilot.sources.catalog import default_registry as catalog_registry
from jobpilot.sources.http import polite_http_factory
from jobpilot.sources.registry import SourceRegistry
from jobpilot.storage.db import make_engine, make_session_factory, upgrade_to_head


class ExitCode(IntEnum):
    OK = 0
    RUN_FAILED = 1
    USAGE = 2
    PARTIAL = 3
    CONFIG = 4
    NOT_FOUND = 5


def default_registry() -> SourceRegistry:
    return catalog_registry()


def default_secrets(settings: AppSettings) -> SecretProvider:
    providers: list[SecretProvider] = [KeyringSecretProvider(settings.secrets.keyring_service)]
    if settings.secrets.allow_env_fallback:
        providers.append(EnvSecretProvider())
    return ChainSecretProvider(providers)


@dataclass(frozen=True)
class Deps:
    """Injection points (tests swap in fake sources, keyring and clock)."""

    registry_factory: Callable[[], SourceRegistry] = default_registry
    http_factory: HttpFactory | None = None  # None: the polite HTTP client from settings
    secrets_factory: Callable[[AppSettings], SecretProvider] = default_secrets
    keyring_factory: Callable[[AppSettings], KeyringSecretProvider] = field(
        default=lambda s: KeyringSecretProvider(s.secrets.keyring_service)
    )
    clock: Clock | None = None
    sleep: Callable[[float], None] = time.sleep
    open_browser: bool = True  # approve: open the application page for you


@dataclass
class State:
    root: Path
    deps: Deps


# ------------------------------------------------------------------------- helpers


def _fail(code: ExitCode, message: str) -> NoReturn:
    typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(int(code))


def _echo(text: str) -> None:
    if not can_encode(text, sys.stdout.encoding):
        text = text.encode("ascii", "replace").decode("ascii")
    typer.echo(text)


def _load(state: State) -> ConfigBundle:
    try:
        return load_config(state.root)
    except (ConfigError, ValidationError) as exc:
        _fail(ExitCode.CONFIG, str(exc))


def _setup_logging(bundle: ConfigBundle, verbose: bool) -> None:
    log_cfg = bundle.settings.logging
    configure_logging(
        level="DEBUG" if verbose else log_cfg.level,
        log_file=bundle.path(log_cfg.file) if log_cfg.file else None,
        console=verbose,
    )


@contextmanager
def _database(db_path: Path, *, dry_run: bool) -> Iterator[sessionmaker[Session]]:
    """A session factory for the real database, or — for a dry run — for a throwaway
    snapshot of it. A dry run never opens the real database for writing."""
    if not dry_run:
        upgrade_to_head(db_path)
        engine = make_engine(db_path)
        try:
            yield make_session_factory(engine)
        finally:
            engine.dispose()
        return
    workdir = Path(tempfile.mkdtemp(prefix="jobpilot-dryrun-"))
    snapshot = workdir / "snapshot.db"
    try:
        if db_path.is_file():
            source = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
            target = sqlite3.connect(snapshot)
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
        upgrade_to_head(snapshot)
        engine = make_engine(snapshot)
        try:
            yield make_session_factory(engine)
        finally:
            engine.dispose()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _exit_code(results: list[RunResult]) -> ExitCode:
    statuses = {r.status for r in results}
    if RunStatus.FAILED in statuses:
        return ExitCode.RUN_FAILED
    if RunStatus.PARTIAL in statuses:
        return ExitCode.PARTIAL
    return ExitCode.OK


# ---------------------------------------------------------------------------- app


def build_app(deps: Deps | None = None) -> typer.Typer:
    deps = deps or Deps()
    app = typer.Typer(
        name="jobpilot",
        help="JobPilot: find jobs and people worth contacting, prepare everything, and wait "
        "for your approval. Nothing is ever submitted or sent without it.",
        no_args_is_help=True,
        add_completion=False,
        pretty_exceptions_enable=False,
    )
    secrets_app = typer.Typer(
        help="Manage API keys in the system credential store (Windows Credential Manager).",
        no_args_is_help=True,
    )
    app.add_typer(secrets_app, name="secrets")

    @app.callback()
    def main(
        ctx: typer.Context,
        root: Annotated[
            Path,
            typer.Option(
                envvar="JOBPILOT_ROOT",
                help="Project directory containing config/ and data/.",
                file_okay=False,
            ),
        ] = Path(),
    ) -> None:
        ctx.obj = State(root=root.resolve(), deps=deps)

    # ------------------------------------------------------------------- run

    @app.command()
    def run(
        ctx: typer.Context,
        profile: Annotated[
            list[str] | None,
            typer.Option(
                "--profile",
                "-p",
                help="Search profile to run (repeatable). Default: every enabled profile.",
            ),
        ] = None,
        dry_run: Annotated[
            bool,
            typer.Option(
                "--dry-run",
                help="Discover, score and select, but save nothing (uses a throwaway copy).",
            ),
        ] = False,
        output_json: Annotated[
            bool, typer.Option("--json", help="Print the structured result as JSON.")
        ] = False,
        verbose: Annotated[
            bool, typer.Option("--verbose", "-v", help="Also stream structured logs to stderr.")
        ] = False,
    ) -> None:
        """Run the discovery pipeline for one or more search profiles."""
        state: State = ctx.obj
        bundle = _load(state)
        _setup_logging(bundle, verbose)
        names = profile or [n for n, sp in sorted(bundle.search_profiles.items()) if sp.enabled]
        if not names:
            _fail(ExitCode.CONFIG, "no enabled search profiles in config/search_profiles/")
        unknown = [n for n in names if n not in bundle.search_profiles]
        if unknown:
            known = ", ".join(sorted(bundle.search_profiles)) or "none"
            _fail(
                ExitCode.CONFIG, f"unknown search profile(s): {', '.join(unknown)} (known: {known})"
            )

        results: list[RunResult] = []
        db_path = bundle.path(bundle.settings.database.path)
        with _database(db_path, dry_run=dry_run) as factory:
            manager = Manager(
                bundle,
                factory,
                state.deps.registry_factory(),
                state.deps.secrets_factory(bundle.settings),
                http_factory=state.deps.http_factory or polite_http_factory(bundle.settings.http),
                clock=state.deps.clock,
                sleep=state.deps.sleep,
            )
            for name in names:
                try:
                    result = manager.run(name, dry_run=dry_run)
                except (ConfigError, ValidationError) as exc:
                    _fail(ExitCode.CONFIG, str(exc))
                results.append(result)
                if not output_json:
                    unicode = can_encode("─—", sys.stdout.encoding)
                    _echo(render_run(result, unicode=unicode))
                    _echo("")
        if output_json:
            typer.echo(json.dumps([r.model_dump(mode="json") for r in results], indent=2))
        raise typer.Exit(int(_exit_code(results)))

    # ------------------------------------------------------------------ runs

    @app.command()
    def runs(
        ctx: typer.Context,
        run_id: Annotated[
            str | None,
            typer.Argument(help="Show one run in detail (full id or a unique prefix of 6+)."),
        ] = None,
        limit: Annotated[
            int, typer.Option("--limit", "-n", min=1, max=500, help="How many runs to list.")
        ] = 20,
        output_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
    ) -> None:
        """List previous runs, or show one run's summary, selections and problems."""
        state: State = ctx.obj
        bundle = _load(state)
        db_path = bundle.path(bundle.settings.database.path)
        if not db_path.is_file():
            if run_id:
                _fail(ExitCode.NOT_FOUND, "no runs recorded yet")
            typer.echo("No runs recorded yet. Start one with: jobpilot run")
            raise typer.Exit(int(ExitCode.OK))
        with _database(db_path, dry_run=False) as factory, factory() as session:
            if run_id is None:
                rows = list_runs(session, limit)
                if output_json:
                    typer.echo(
                        json.dumps(
                            [
                                {
                                    "run_id": r.run.id,
                                    "search_profile": r.search_profile,
                                    "status": r.run.status.value,
                                    "started_at": r.run.started_at.isoformat(),
                                    "duration_seconds": r.duration_seconds,
                                    "metrics": r.run.metrics,
                                }
                                for r in rows
                            ],
                            indent=2,
                        )
                    )
                    raise typer.Exit(int(ExitCode.OK))
                if not rows:
                    typer.echo("No runs recorded yet. Start one with: jobpilot run")
                    raise typer.Exit(int(ExitCode.OK))
                header = (
                    f"{'RUN ID':<26}  {'STARTED (UTC)':<16}  {'PROFILE':<18}  {'STATUS':<9}  "
                    f"{'DURATION':>8}  {'FOUND':>5}  {'NEW':>4}  {'SEL':>3}"
                )
                typer.echo(header)
                for r in rows:
                    metrics = r.run.metrics or {}
                    duration = (
                        format_duration(r.duration_seconds)
                        if r.duration_seconds is not None
                        else "-"
                    )
                    typer.echo(
                        f"{r.run.id:<26}  {r.run.started_at:%Y-%m-%d %H:%M}  "
                        f"{(r.search_profile or '?')[:18]:<18}  {r.run.status.value:<9}  "
                        f"{duration:>8}  {metrics.get('listings_discovered', 0):>5}  "
                        f"{metrics.get('new_jobs', 0):>4}  {metrics.get('selected', 0):>3}"
                    )
                raise typer.Exit(int(ExitCode.OK))

            try:
                resolved = resolve_run_id(session, run_id)
                result, problems = load_run(session, resolved)
            except NotFoundError as exc:
                _fail(ExitCode.NOT_FOUND, str(exc))
            if output_json:
                payload = result.model_dump(mode="json")
                payload["events"] = [
                    {"at": e.at.isoformat(), "level": e.level.value, "event": e.event,
                     "component": e.component, "error_type": e.error_type, "data": e.data}
                    for e in problems
                ]  # fmt: skip
                typer.echo(json.dumps(payload, indent=2))
                raise typer.Exit(int(ExitCode.OK))
            _echo(render_run(result, unicode=can_encode("─—", sys.stdout.encoding)))
            if problems:
                _echo("")
                _echo("Warnings and errors:")
                for e in problems:
                    detail = e.data.get("message") or e.data.get("reason") or ""
                    kind = f" {e.error_type}" if e.error_type else ""
                    when = f"{e.at:%H:%M:%S}"
                    _echo(f"  {when} {e.level.value:<7} {e.component}: {e.event}{kind} {detail}")
            raise typer.Exit(int(ExitCode.OK))

    # --------------------------------------------------------------- secrets

    def _settings(state: State) -> AppSettings:
        path = state.root / "config" / "settings.yaml"
        try:
            return load_settings(path) if path.is_file() else AppSettings()
        except ValidationError as exc:
            _fail(ExitCode.CONFIG, str(exc))

    @secrets_app.command("set")
    def secrets_set(
        ctx: typer.Context,
        name: Annotated[str, typer.Argument(help="Secret name, e.g. adzuna/app_key")],
    ) -> None:
        """Store a secret. The value is read from a hidden prompt — never pass it as an argument."""
        state: State = ctx.obj
        try:
            validate_secret_name(name)
        except ValueError as exc:
            _fail(ExitCode.USAGE, str(exc))
        settings = _settings(state)
        value: str = typer.prompt(f"Value for {name}", hide_input=True, confirmation_prompt=True)
        if not value.strip():
            _fail(ExitCode.USAGE, "empty value; nothing stored")
        try:
            state.deps.keyring_factory(settings).set(name, value)
        except Exception as exc:  # report the type only; never echo the value
            _fail(ExitCode.RUN_FAILED, f"could not store the secret ({type(exc).__name__})")
        typer.echo(
            f"Stored '{name}' in the system credential store "
            f"(service '{settings.secrets.keyring_service}'). "
            "The value was not displayed or logged."
        )

    @secrets_app.command("check")
    def secrets_check(
        ctx: typer.Context,
        name: Annotated[str, typer.Argument(help="Secret name, e.g. adzuna/app_key")],
    ) -> None:
        """Report whether a secret is configured (never prints the value)."""
        state: State = ctx.obj
        try:
            validate_secret_name(name)
        except ValueError as exc:
            _fail(ExitCode.USAGE, str(exc))
        settings = _settings(state)
        try:
            if state.deps.keyring_factory(settings).get(name) is not None:
                typer.echo(f"'{name}' is configured (system credential store).")
                raise typer.Exit(int(ExitCode.OK))
        except SecretBackendError as exc:
            typer.secho(f"warning: {exc}", fg=typer.colors.YELLOW, err=True)
        if settings.secrets.allow_env_fallback and EnvSecretProvider().get(name) is not None:
            typer.echo(f"'{name}' is configured (environment variable {env_var_for(name)}).")
            raise typer.Exit(int(ExitCode.OK))
        typer.echo(f"'{name}' is not configured. Set it with: jobpilot secrets set {name}")
        raise typer.Exit(int(ExitCode.NOT_FOUND))

    from jobpilot.cli_today import register  # deferred: cli_today imports helpers from here

    register(app)
    return app


def main() -> None:
    build_app()()
