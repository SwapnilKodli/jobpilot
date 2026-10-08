from __future__ import annotations

from jobpilot.today.opportunities import (
    Opportunity,
    application_value,
    email_value,
    follow_up_value,
    outcome_stats,
    rank,
    short_ref,
)


def opp(ref: str, value: float, minutes: int) -> Opportunity:
    return Opportunity(ref, "review_email", "Co", "t", value, minutes)


def test_rank_by_value_then_speed() -> None:
    ordered = rank([opp("E-1", 80, 5), opp("E-2", 90, 10), opp("E-3", 80, 2)])
    assert [o.ref for o in ordered] == ["E-2", "E-3", "E-1"]


def test_two_pronged_companies_rank_higher() -> None:
    alone, _ = application_value(70, tailored=False, also_outreach=False)
    both, why = application_value(70, tailored=False, also_outreach=True)
    assert both == alone + 10
    assert any("decision-maker" in w for w in why)
    assert email_value(80, 90, also_application=True)[0] == 95
    assert application_value(98, tailored=True, also_outreach=True)[0] == 100  # clamped


def test_follow_ups_decay_by_step() -> None:
    assert follow_up_value(50, 1)[0] > follow_up_value(50, 2)[0]


def test_outcome_stats_by_variant() -> None:
    stats = outcome_stats(
        [("B / q1", True, True), ("B / q1", False, False), ("A / q2", True, False)]
    )
    assert (stats.sent, stats.replied, stats.positive) == (3, 2, 1)
    assert stats.by_variant == {"B / q1": (2, 1), "A / q2": (1, 1)}
    assert round(stats.reply_rate, 2) == 0.67
    assert outcome_stats([]).reply_rate == 0


def test_short_ref() -> None:
    assert short_ref("email", "01JABCDEFGHJKMNPQRSTVWXYZ0") == "E-VWXYZ0"
