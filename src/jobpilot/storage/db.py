"""Engine/session helpers for SQLite."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from jobpilot.storage.ddl import trigger_statements
from jobpilot.storage.models import Base

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def sqlite_url(path: Path | str) -> str:
    if str(path) == ":memory:":
        return "sqlite+pysqlite:///:memory:"
    return f"sqlite+pysqlite:///{Path(path).as_posix()}"


def make_engine(path: Path | str, echo: bool = False) -> Engine:
    """SQLite engine with foreign keys enforced and WAL journaling for file databases."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(sqlite_url(path), echo=echo)
    in_memory = str(path) == ":memory:"

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        if not in_memory:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


def create_schema(engine: Engine) -> None:
    """Create all tables + triggers directly (tests, throwaway DBs). Real DBs use Alembic."""
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for statement in trigger_statements():
            conn.execute(text(statement))


def upgrade_to_head(db_path: Path | str) -> None:
    """Apply Alembic migrations to the database at `db_path`."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", sqlite_url(db_path))
    command.upgrade(cfg, "head")


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Commit on success, roll back on any exception."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
