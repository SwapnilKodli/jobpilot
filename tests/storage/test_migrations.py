"""The Alembic migration and the ORM metadata must describe the same database."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text

from jobpilot.storage.db import create_schema, make_engine, upgrade_to_head
from jobpilot.storage.models import Base


def _describe(engine: Engine) -> dict[str, Any]:
    insp = inspect(engine)
    out: dict[str, Any] = {}
    for table in sorted(t for t in insp.get_table_names() if t != "alembic_version"):
        out[table] = {
            "columns": sorted(
                (c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(table)
            ),
            "pk": insp.get_pk_constraint(table)["constrained_columns"],
            "fks": sorted(
                (tuple(f["constrained_columns"]), f["referred_table"])
                for f in insp.get_foreign_keys(table)
            ),
            "uniques": sorted(tuple(u["column_names"]) for u in insp.get_unique_constraints(table)),
            "indexes": sorted(
                (i["name"], tuple(i["column_names"]), bool(i["unique"]))
                for i in insp.get_indexes(table)
            ),
            "checks": sorted(c["name"] or "" for c in insp.get_check_constraints(table)),
        }
    with engine.connect() as conn:
        out["__triggers__"] = sorted(
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'"))
        )
    return out


def test_migration_matches_metadata(tmp_path: Path) -> None:
    migrated_path = tmp_path / "migrated.db"
    upgrade_to_head(migrated_path)
    migrated = make_engine(migrated_path)
    direct = make_engine(tmp_path / "direct.db")
    create_schema(direct)

    assert _describe(migrated) == _describe(direct)

    with migrated.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
    migrated.dispose()
    direct.dispose()


def test_upgrade_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "db.db"
    upgrade_to_head(path)
    upgrade_to_head(path)
    engine = make_engine(path)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0002"
    engine.dispose()
