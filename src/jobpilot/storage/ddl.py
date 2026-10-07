"""Raw DDL that the ORM metadata can't express: append-only triggers.

Used by both ``create_schema`` (tests/dev) and the Alembic migration, so the two paths
cannot drift (tests/storage/test_migrations.py checks it).
"""

from __future__ import annotations

from typing import Final

APPEND_ONLY_TABLES: Final = ("application_transitions", "outreach_events")


def trigger_statements(tables: tuple[str, ...] = APPEND_ONLY_TABLES) -> list[str]:
    statements: list[str] = []
    for table in tables:
        for op in ("UPDATE", "DELETE"):
            statements.append(
                f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_{op.lower()} "
                f"BEFORE {op} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            )
    return statements


def drop_trigger_statements(tables: tuple[str, ...] = APPEND_ONLY_TABLES) -> list[str]:
    return [
        f"DROP TRIGGER IF EXISTS trg_{table}_no_{op}"
        for table in tables
        for op in ("update", "delete")
    ]
