"""Outreach quality gate: 0-100 with reasons. Below the threshold, or with any blocking
finding, a draft cannot be approved or sent."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from jobpilot.outreach.config import QualityConfig
from jobpilot.outreach.writer import EmailDraft
from jobpilot.profile.claims import check_claims
from jobpilot.profile.models import CandidateProfile

_URL = re.compile(r"https?://\S+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    points: float
    max_points: float
    detail: str


@dataclass(slots=True)
class QualityReport:
    score: float
    eligible: bool
    checks: list[Check]
    blocking: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "eligible": self.eligible,
            "blocking": self.blocking,
            "checks": [asdict(c) for c in self.checks],
        }


def _words(text: str) -> list[str]:
    return re.findall(r"[\w'’-]+", text)


def _shingles(text: str, n: int = 5) -> set[tuple[str, ...]]:
    w = [x.lower() for x in _words(text)]
    return {tuple(w[i : i + n]) for i in range(max(0, len(w) - n + 1))}


def similarity(a: str, b: str) -> float:
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def evaluate(
    draft: EmailDraft,
    *,
    profile: CandidateProfile,
    evidence_texts: dict[str, str],
    recipient_names: Sequence[str],
    recipient_role_rank: int,
    priority_len: int,
    overlap: Sequence[str],
    previous_bodies: Sequence[str],
    config: QualityConfig,
    is_follow_up: bool = False,
) -> QualityReport:
    body_main = draft.body.rsplit("\n\n", 1)[0] if "\n\n" in draft.body else draft.body
    checks: list[Check] = []
    blocking: list[str] = []
    lower = draft.body.lower()

    # 1. Claims about you: cited facts verified, no blocked values, no invented numbers.
    sources = [*evidence_texts.values(), *recipient_names, draft.subject]
    violations = check_claims(profile, draft.cited_fact_ids, draft.body, other_sources=sources)
    if violations:
        blocking += [f"claim: {v.detail}" for v in violations]
    claims_detail = (
        f"{len(violations)} unsupported claim(s)" if violations else "all trace to verified facts"
    )
    checks.append(Check("candidate_claims", 0 if violations else 25, 25, claims_detail))

    # 2. Claims about them: every company statement cites stored, sourced evidence.
    unknown = [e for e in draft.cited_evidence_ids if e not in evidence_texts]
    if not is_follow_up and (not draft.cited_evidence_ids or unknown):
        blocking.append("company statement without sourced evidence")
        checks.append(Check("company_claims", 0, 15, "no sourced evidence cited"))
    else:
        checks.append(Check("company_claims", 15, 15, "company statements cite sourced evidence"))

    # 3. Length.
    n = len(_words(body_main))
    lo, hi = (
        (config.follow_up_min_words, config.follow_up_max_words)
        if is_follow_up
        else (config.min_words, config.max_words)
    )
    if lo <= n <= hi:
        checks.append(Check("length", 10, 10, f"{n} words"))
    elif n <= config.hard_max_words and n >= lo // 2:
        checks.append(Check("length", 5, 10, f"{n} words (target {lo}-{hi})"))
    else:
        checks.append(Check("length", 0, 10, f"{n} words (target {lo}-{hi})"))

    # 4. Exactly one clear call to action.
    questions = draft.body.count("?")
    checks.append(
        Check(
            "single_cta",
            10 if questions == 1 else 0,
            10,
            f"{questions} question(s); want exactly 1",
        )
    )

    # 5. Generic filler.
    filler = [p for p in config.banned_phrases if p.lower() in lower]
    checks.append(
        Check(
            "no_filler",
            10 if not filler else 0,
            10,
            "none" if not filler else f"found: {', '.join(filler)}",
        )
    )

    # 6. Spam risk.
    spam = [
        p for p in config.spam_phrases if re.search(rf"(?<!\w){re.escape(p.lower())}(?!\w)", lower)
    ]
    allowed = {a.upper() for a in config.allowed_acronyms}
    shouting = [
        w for w in _words(draft.body) if len(w) > 3 and w.isupper() and w.upper() not in allowed
    ]
    links = len(_URL.findall(draft.body))
    risk = []
    if spam:
        risk.append(f"spam words: {', '.join(spam)}")
    if shouting:
        risk.append(f"ALL CAPS: {', '.join(shouting[:3])}")
    if draft.body.count("!") > 1:
        risk.append("several exclamation marks")
    if links > config.max_links:
        risk.append(f"{links} links")
    checks.append(
        Check("spam_risk", 10 if not risk else 0, 10, "low" if not risk else "; ".join(risk))
    )

    # 7. Readability.
    sentences = [s for s in _SENTENCE.split(body_main) if _words(s)]
    longest = max((len(_words(s)) for s in sentences), default=0)
    ok = longest <= config.max_sentence_words
    checks.append(Check("readability", 5 if ok else 0, 5, f"longest sentence {longest} words"))

    # 8. Relevance: right person, real overlap.
    role_points = 5 if recipient_role_rank < priority_len else 0
    overlap_points = 5 if overlap or is_follow_up else 0
    overlap_text = ", ".join(overlap) or "none"
    relevance = f"recipient role rank {recipient_role_rank}; overlap: {overlap_text}"
    checks.append(Check("relevance", role_points + overlap_points, 10, relevance))

    # 9. Not a copy of something you already sent.
    sim = max((similarity(draft.body, b) for b in previous_bodies), default=0.0)
    checks.append(
        Check(
            "originality",
            5 if sim <= config.max_similarity else 0,
            5,
            f"max overlap with past emails {sim:.0%}",
        )
    )

    score = round(sum(c.points for c in checks), 1)
    subj_words = len(_words(draft.subject))
    if not draft.subject.strip() or subj_words > config.subject_max_words:
        score = max(0.0, score - 5)
        checks.append(Check("subject", -5, 0, f"subject has {subj_words} words"))
    eligible = not blocking and score >= config.threshold
    return QualityReport(score=score, eligible=eligible, checks=checks, blocking=blocking)
