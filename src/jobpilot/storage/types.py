"""Column types for SQLite."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Dialect, Enum, String
from sqlalchemy.types import TypeDecorator

from jobpilot.domain.clock import ensure_utc


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes stored as ISO-8601 text.

    SQLite has no datetime type; storing naive values silently loses the zone. This type
    refuses naive datetimes on the way in and returns aware UTC values on the way out.
    """

    impl = String(32)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return ensure_utc(value).isoformat(timespec="microseconds")

    def process_result_value(self, value: str | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return ensure_utc(datetime.fromisoformat(value))


class ISODate(TypeDecorator[date]):
    impl = String(10)
    cache_ok = True

    def process_bind_param(self, value: date | None, dialect: Dialect) -> str | None:
        return value.isoformat() if value is not None else None

    def process_result_value(self, value: str | None, dialect: Dialect) -> date | None:
        return date.fromisoformat(value) if value is not None else None


def enum_column(enum_cls: type[StrEnum], name: str) -> Enum:
    """Enum stored as its string value, with a named CHECK constraint."""

    def values(e: Any) -> list[str]:
        return [m.value for m in e]

    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        length=32,
        values_callable=values,
    )
