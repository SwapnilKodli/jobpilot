"""Structural rules that keep JobPilot safe as it grows. These scan the source tree."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from jobpilot.storage.models import Base

SRC = Path(__file__).resolve().parents[2] / "src" / "jobpilot"


def modules(package: str = "") -> Iterator[tuple[Path, ast.Module]]:
    root = SRC / package if package else SRC
    for path in sorted(root.rglob("*.py")):
        if "migrations" in path.parts:
            continue
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def rel(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def imported_modules(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        # A source must not be able to touch jobs or applications.
        ("sources", ("jobpilot.storage", "jobpilot.services", "sqlalchemy")),
        # Pure layers: no persistence, no network.
        (
            "domain",
            ("jobpilot.storage", "jobpilot.services", "sqlalchemy", "httpx", "requests", "socket"),
        ),
        (
            "pipeline",
            ("jobpilot.storage", "jobpilot.services", "sqlalchemy", "httpx", "requests", "socket"),
        ),
        (
            "scoring",
            (
                "jobpilot.storage",
                "jobpilot.services",
                "sqlalchemy",
                "httpx",
                "requests",
                "socket",
                "jobpilot.llm",
            ),
        ),
        ("profile", ("jobpilot.storage", "jobpilot.services", "httpx", "requests")),
    ],
)
def test_import_boundaries(package: str, forbidden: tuple[str, ...]) -> None:
    violations = [
        f"{rel(path)} imports {mod}"
        for path, tree in modules(package)
        for mod in imported_modules(tree)
        if any(mod == f or mod.startswith(f + ".") for f in forbidden)
    ]
    assert violations == []


def test_no_llm_sdk_outside_llm_package() -> None:
    violations = [
        f"{rel(path)} imports {mod}"
        for path, tree in modules()
        if "llm" not in path.relative_to(SRC).parts
        for mod in imported_modules(tree)
        if mod.split(".")[0] in {"anthropic", "openai"}
    ]
    assert violations == []


def _owner_of_status_assignments(tree: ast.Module) -> Iterator[int]:
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr == "status":
                yield node.lineno


def test_only_services_assign_status() -> None:
    allowed = {
        "services/applications.py",
        "services/jobs.py",
        "services/runs.py",
        "services/outreach.py",
    }
    violations = [
        f"{rel(path)}:{line}"
        for path, tree in modules()
        if rel(path) not in allowed
        for line in _owner_of_status_assignments(tree)
    ]
    assert violations == []


def test_only_application_service_creates_applications() -> None:
    violations = []
    for path, tree in modules():
        if rel(path) == "services/applications.py":
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id
                in {
                    "Application",
                    "ApplicationTransition",
                }
            ):
                violations.append(f"{rel(path)}:{node.lineno}")
    assert violations == []


def test_system_code_never_acts_as_the_user() -> None:
    """`Actor.USER` may only be supplied by user-facing entry points (future web/ and cli),
    never by orchestration, sources, scoring or services."""
    allowed_prefixes = ("domain/", "web/", "cli")
    violations = []
    for path, tree in modules():
        if rel(path).startswith(allowed_prefixes):
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "USER"
                and isinstance(node.value, ast.Name)
                and node.value.id == "Actor"
            ):
                violations.append(f"{rel(path)}:{node.lineno}")
    assert violations == []


def test_environment_reads_are_jobpilot_prefixed() -> None:
    """Nothing reads ANTHROPIC_* or any other tool's variables as configuration."""
    violations = []
    for path, tree in modules():
        for node in ast.walk(tree):
            name: ast.expr | None = None
            if isinstance(node, ast.Call):
                func = node.func
                is_getenv = (
                    isinstance(func, ast.Attribute)
                    and func.attr in {"getenv", "get"}
                    and (
                        (isinstance(func.value, ast.Name) and func.value.id == "os")
                        or (isinstance(func.value, ast.Attribute) and func.value.attr == "environ")
                    )
                )
                if is_getenv and node.args:
                    name = node.args[0]
            elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute):
                if node.value.attr == "environ":
                    name = node.slice
            if (
                isinstance(name, ast.Constant)
                and isinstance(name.value, str)
                and not name.value.startswith("JOBPILOT_")
            ):
                violations.append(f"{rel(path)}:{node.lineno} reads {name.value}")
    assert violations == []


def test_no_print_in_library_code() -> None:
    violations = [
        f"{rel(path)}:{node.lineno}"
        for path, tree in modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
    ]
    assert violations == []


CREDENTIAL_COLUMN = re.compile(
    r"pass(word|wd)|secret|(?<![a-z])token(?!s)|api[_-]?key|credential|cookie|private[_-]?key|otp"
)


def test_no_credential_columns_in_database() -> None:
    columns = [f"{t.name}.{c.name}" for t in Base.metadata.tables.values() for c in t.columns]
    assert [c for c in columns if CREDENTIAL_COLUMN.search(c)] == []
    assert len(columns) > 50  # sanity: the scan actually saw the schema
