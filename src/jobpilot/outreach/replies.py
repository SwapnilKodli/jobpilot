"""Reply classification (rule-based V0) and the recommended next action."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from jobpilot.domain.enums import ContactStatus, ReplyClass

_RULES: Final[list[tuple[ReplyClass, re.Pattern[str]]]] = [
    (
        ReplyClass.OPT_OUT,
        re.compile(
            r"(?i)unsubscribe|remove me|stop (emailing|contacting)|do not (email|contact)|don'?t (email|contact) me|please stop"
        ),
    ),
    (
        ReplyClass.OUT_OF_OFFICE,
        re.compile(
            r"(?i)out of (the )?office|on (annual |parental )?leave|automatic reply|auto-?reply|away until"
        ),
    ),
    (
        ReplyClass.AUTOMATED,
        re.compile(r"(?i)do not reply|no-?reply|this mailbox is not monitored|ticket (number|#)"),
    ),
    (
        ReplyClass.REFERRAL,
        re.compile(
            r"(?i)talk to|reach out to|speak (with|to)|loop(ing)? in|cc'?ing|connect(ing)? you with|introduc(e|ing) you|forward(ed|ing) (this|your)|our (cto|ceo|cpo|head of|vp)"
        ),
    ),
    (
        ReplyClass.MEETING_REQUEST,
        re.compile(
            r"(?i)calendly|schedule|set up (a )?(call|time)|hop on a call|let'?s (talk|chat|connect)|free (on|this|next)|available (on|this|next|for a)|book (a )?(slot|time)"
        ),
    ),
    (
        ReplyClass.NOT_NOW,
        re.compile(
            r"(?i)not (hiring|looking) (right now|at the moment|currently)|not (right )?now|maybe later|revisit|in a few (weeks|months)|next quarter|keep in touch"
        ),
    ),
    (
        ReplyClass.NOT_INTERESTED,
        re.compile(
            r"(?i)not (a (good )?fit|interested)|no (open )?(roles|positions|openings)|we('ll| will) pass|decline|unfortunately"
        ),
    ),
    (
        ReplyClass.INTERESTED,
        re.compile(
            r"(?i)interested|sounds (good|great|interesting)|would love|send (me|over|us)|share (your|more)|resume|cv|portfolio|tell me more|let me know more"
        ),
    ),
]

_NEXT: Final[dict[ReplyClass, str]] = {
    ReplyClass.INTERESTED: "Reply within a day with the specific thing they asked for; propose a time",
    ReplyClass.MEETING_REQUEST: "Confirm a time; prepare a 2-minute walkthrough of the relevant work",
    ReplyClass.QUESTION: "Answer the question directly and briefly",
    ReplyClass.REFERRAL: "Thank them; add the referred person as a target (with source) and draft an intro-based email",
    ReplyClass.NOT_INTERESTED: "Thank them and close the thread; no follow-ups",
    ReplyClass.NOT_NOW: "Thank them; set a reminder to revisit in ~3 months; no follow-ups now",
    ReplyClass.OUT_OF_OFFICE: "Pause follow-ups until they are back",
    ReplyClass.AUTOMATED: "Ignore; keep the follow-up schedule",
    ReplyClass.OPT_OUT: "Stop: suppressed permanently; never contact again",
    ReplyClass.OTHER: "Read and respond personally",
}

STATUS_FOR: Final[dict[ReplyClass, ContactStatus]] = {
    ReplyClass.INTERESTED: ContactStatus.INTERESTED,
    ReplyClass.MEETING_REQUEST: ContactStatus.MEETING,
    ReplyClass.QUESTION: ContactStatus.REPLIED,
    ReplyClass.REFERRAL: ContactStatus.REFERRED,
    ReplyClass.NOT_INTERESTED: ContactStatus.NEGATIVE,
    ReplyClass.NOT_NOW: ContactStatus.NOT_NOW,
    ReplyClass.OUT_OF_OFFICE: ContactStatus.CONTACTED,
    ReplyClass.AUTOMATED: ContactStatus.CONTACTED,
    ReplyClass.OPT_OUT: ContactStatus.OPTED_OUT,
    ReplyClass.OTHER: ContactStatus.REPLIED,
}

#: Replies after which no further automated follow-up may be drafted.
STOPS_FOLLOW_UPS: Final = frozenset(
    set(ReplyClass) - {ReplyClass.OUT_OF_OFFICE, ReplyClass.AUTOMATED}
)


@dataclass(frozen=True, slots=True)
class Classification:
    kind: ReplyClass
    matched: str | None
    next_action: str


def classify(text: str) -> Classification:
    for kind, pattern in _RULES:
        match = pattern.search(text)
        if match:
            return Classification(kind, match.group(0), _NEXT[kind])
    if "?" in text:
        return Classification(ReplyClass.QUESTION, "?", _NEXT[ReplyClass.QUESTION])
    return Classification(ReplyClass.OTHER, None, _NEXT[ReplyClass.OTHER])
