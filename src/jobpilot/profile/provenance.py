"""Where each profile fact came from, and whether it may be used in application material.

Fail-closed: a fact without explicit provenance is ``source: unknown,
status: needs_confirmation`` and therefore unusable. Only ``verified`` facts may be
cited. A fact that records a conflict with another source cannot be ``verified``
until the conflict entry is removed — i.e. until you resolve it.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator


class FactSource(StrEnum):
    RESUME = "resume"
    PORTFOLIO = "portfolio"
    USER_STATEMENT = "user_statement"  # you stated/confirmed it directly
    UNKNOWN = "unknown"


class FactStatus(StrEnum):
    VERIFIED = "verified"
    NEEDS_CONFIRMATION = "needs_confirmation"


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    source: FactSource = FactSource.UNKNOWN
    status: FactStatus = FactStatus.NEEDS_CONFIRMATION
    note: str | None = None
    conflicts_with: str | None = None  # what another source says, verbatim

    @model_validator(mode="after")
    def _conflict_blocks_verification(self) -> Self:
        if self.conflicts_with and self.status == FactStatus.VERIFIED:
            raise ValueError(
                "a fact with an unresolved conflict cannot be verified; resolve it and "
                "remove conflicts_with first"
            )
        if self.status == FactStatus.VERIFIED and self.source == FactSource.UNKNOWN:
            raise ValueError("a verified fact needs a known source")
        return self

    @property
    def usable(self) -> bool:
        return self.status == FactStatus.VERIFIED


UNVERIFIED = Provenance()
