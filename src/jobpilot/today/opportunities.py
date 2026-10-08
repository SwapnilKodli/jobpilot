"""The unified opportunity queue (pure).

Every pending action — from either engine — becomes an ``Opportunity`` with a 0-100 value,
an estimate of your minutes, the reasons for the value, and the exact command to act on
it. "What should I do today" is the top of this list.

The value is deliberately simple and explained, not learned yet: once enough replies and
interviews are recorded, the weights here are what to revisit (see ``outcome_stats``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

#: One-letter prefixes for the short refs you type: A-7K2QXM, E-3HD9PQ, T-...
PREFIX = {"application": "A", "email": "E", "target": "T"}


def short_ref(kind: str, entity_id: str) -> str:
    return f"{PREFIX[kind]}-{entity_id[-6:]}"


@dataclass(frozen=True, slots=True)
class Opportunity:
    ref: str
    action: str  # review_application | submit_application | review_email | review_follow_up
    #              send_prepared | answer_reply | find_contact | fix_package
    company: str
    title: str
    value: float
    minutes: int
    why: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()


def rank(items: Iterable[Opportunity]) -> list[Opportunity]:
    """Highest value first; among equals, the quicker one; then a stable order."""
    return sorted(items, key=lambda o: (-o.value, o.minutes, o.ref))


def clamp(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 1)


# ------------------------------------------------------------------ value functions


def application_value(
    job_score: float, *, tailored: bool, also_outreach: bool
) -> tuple[float, list[str]]:
    why = [f"match {job_score:.0f}/100"]
    value = job_score
    if tailored:
        why.append("high fit: worth tailored materials")
    if also_outreach:
        value += 10
        why.append("+10 you can also reach a decision-maker there")
    return clamp(value), why


def email_value(
    target_score: float, quality: float, *, also_application: bool
) -> tuple[float, list[str]]:
    why = [f"target {target_score:.0f}/100", f"email quality {quality:.0f}/100"]
    value = 0.5 * target_score + 0.5 * quality
    if also_application:
        value += 10
        why.append("+10 you are applying there too")
    return clamp(value), why


def follow_up_value(target_score: float, step: int) -> tuple[float, list[str]]:
    value = 60 + 0.2 * target_score - 5 * (step - 1)
    return clamp(value), [f"follow-up #{step} is due", "unanswered emails rarely get a reply"]


@dataclass(slots=True)
class OutcomeStats:
    """Your own results, per variant, so the formula can be revised from evidence."""

    sent: int = 0
    replied: int = 0
    positive: int = 0
    #: variant ("structure / CTA") -> (sent, replied)
    by_variant: dict[str, tuple[int, int]] = field(default_factory=dict)

    @property
    def reply_rate(self) -> float:
        return self.replied / self.sent if self.sent else 0.0


def outcome_stats(threads: Sequence[tuple[str, bool, bool]]) -> OutcomeStats:
    """``threads``: one (variant, replied, positive) per initial email sent."""
    stats = OutcomeStats()
    for variant, replied, positive in threads:
        stats.sent += 1
        stats.replied += int(replied)
        stats.positive += int(positive)
        s, r = stats.by_variant.get(variant, (0, 0))
        stats.by_variant[variant] = (s + 1, r + int(replied))
    return stats
