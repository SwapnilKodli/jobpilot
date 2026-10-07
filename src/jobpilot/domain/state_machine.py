"""Explicit state machines for jobs and applications.

The transition tables below are the single definition of what may happen. Services check
every change against them (including *who* may make it), and the ORM refuses any status
change that is not an edge in the table, even if a caller bypasses the service.

Human-control invariants for applications (tested exhaustively):
* every edge into APPROVED is USER-only;
* SUBMITTED is reachable only through APPROVED;
* SUBMITTED itself is USER-only — the system can at most report BLOCKED_NEEDS_HUMAN.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

from jobpilot.domain.enums import (
    Actor,
    ApplicationStatus,
    ApprovalStatus,
    JobStatus,
    OutreachMessageStatus,
)
from jobpilot.domain.errors import ActorNotPermitted, IllegalTransition

USER = frozenset({Actor.USER})
SYSTEM = frozenset({Actor.SYSTEM})
ANYONE = frozenset({Actor.USER, Actor.SYSTEM})


@dataclass(frozen=True, slots=True)
class Edge[S: StrEnum]:
    source: S
    target: S
    actors: frozenset[Actor]


class StateMachine[S: StrEnum]:
    def __init__(
        self,
        name: str,
        states: type[S],
        initial: Iterable[S],
        edges: Iterable[tuple[S, S, frozenset[Actor]]],
    ) -> None:
        self.name = name
        self.states = states
        self.initial: frozenset[S] = frozenset(initial)
        self._edges: dict[tuple[S, S], frozenset[Actor]] = {}
        for src, dst, actors in edges:
            if src == dst:
                raise ValueError(f"{name}: self-loop {src} is not a transition")
            if (src, dst) in self._edges:
                raise ValueError(f"{name}: duplicate edge {src} -> {dst}")
            if not actors:
                raise ValueError(f"{name}: edge {src} -> {dst} has no permitted actor")
            self._edges[(src, dst)] = actors

    def edges(self) -> Iterator[Edge[S]]:
        for (src, dst), actors in self._edges.items():
            yield Edge(src, dst, actors)

    def is_edge(self, source: S, target: S) -> bool:
        return (source, target) in self._edges

    def actors_for(self, source: S, target: S) -> frozenset[Actor]:
        return self._edges.get((source, target), frozenset())

    def targets(self, source: S) -> frozenset[S]:
        return frozenset(dst for (src, dst) in self._edges if src == source)

    def is_terminal(self, state: S) -> bool:
        return not self.targets(state)

    def check(self, source: S | None, target: S, actor: Actor) -> None:
        """Raise unless `actor` may move from `source` to `target`.
        ``source=None`` means creation, which must land in an initial state."""
        if source is None:
            if target not in self.initial:
                raise IllegalTransition(f"{self.name}: cannot be created in state {target}")
            return
        actors = self._edges.get((source, target))
        if actors is None:
            allowed = ", ".join(sorted(self.targets(source))) or "none (terminal)"
            raise IllegalTransition(
                f"{self.name}: {source} -> {target} is not allowed (from {source}: {allowed})"
            )
        if actor not in actors:
            raise ActorNotPermitted(
                f"{self.name}: {source} -> {target} may only be performed by "
                f"{', '.join(sorted(actors))}, not {actor}"
            )


J = JobStatus
JOB_MACHINE: StateMachine[JobStatus] = StateMachine(
    "job",
    JobStatus,
    initial=[J.DISCOVERED],
    edges=[
        (J.DISCOVERED, J.SCREENED, SYSTEM),
        (J.SCREENED, J.SHORTLISTED, ANYONE),
        (J.SCREENED, J.DISMISSED, ANYONE),
        (J.SHORTLISTED, J.DISMISSED, ANYONE),
        (J.DISMISSED, J.SHORTLISTED, USER),
        (J.DISCOVERED, J.EXPIRED, SYSTEM),
        (J.SCREENED, J.EXPIRED, SYSTEM),
        (J.SHORTLISTED, J.EXPIRED, SYSTEM),
        (J.EXPIRED, J.DISCOVERED, SYSTEM),
    ],
)

A = ApplicationStatus
APPLICATION_MACHINE: StateMachine[ApplicationStatus] = StateMachine(
    "application",
    ApplicationStatus,
    initial=[A.MATERIALS_PENDING],
    edges=[
        # preparation
        (A.MATERIALS_PENDING, A.READY_FOR_REVIEW, ANYONE),
        (A.MATERIALS_PENDING, A.SKIPPED, USER),
        # human review
        (A.READY_FOR_REVIEW, A.APPROVED, USER),
        (A.READY_FOR_REVIEW, A.USER_REJECTED, USER),
        (A.READY_FOR_REVIEW, A.SAVED_FOR_LATER, USER),
        (A.READY_FOR_REVIEW, A.SKIPPED, USER),
        (A.READY_FOR_REVIEW, A.MATERIALS_PENDING, ANYONE),  # regenerate
        (A.SAVED_FOR_LATER, A.READY_FOR_REVIEW, USER),
        (A.SKIPPED, A.READY_FOR_REVIEW, USER),
        (A.APPROVED, A.READY_FOR_REVIEW, USER),  # revoke approval to edit
        # application (human-assisted)
        (A.APPROVED, A.APPLICATION_OPENED, USER),
        (A.APPROVED, A.WITHDRAWN, USER),
        (A.APPLICATION_OPENED, A.APPROVED, USER),  # closed without submitting
        (A.APPLICATION_OPENED, A.SUBMITTED, USER),
        (A.APPLICATION_OPENED, A.BLOCKED_NEEDS_HUMAN, SYSTEM),
        (A.APPLICATION_OPENED, A.WITHDRAWN, USER),
        (A.BLOCKED_NEEDS_HUMAN, A.APPLICATION_OPENED, USER),
        (A.BLOCKED_NEEDS_HUMAN, A.SUBMITTED, USER),
        (A.BLOCKED_NEEDS_HUMAN, A.WITHDRAWN, USER),
        # outcomes
        (A.SUBMITTED, A.INTERVIEWING, USER),
        (A.SUBMITTED, A.EMPLOYER_REJECTED, USER),
        (A.SUBMITTED, A.NO_RESPONSE, USER),
        (A.SUBMITTED, A.OFFER, USER),
        (A.SUBMITTED, A.WITHDRAWN, USER),
        (A.NO_RESPONSE, A.INTERVIEWING, USER),
        (A.NO_RESPONSE, A.EMPLOYER_REJECTED, USER),
        (A.INTERVIEWING, A.OFFER, USER),
        (A.INTERVIEWING, A.EMPLOYER_REJECTED, USER),
        (A.INTERVIEWING, A.WITHDRAWN, USER),
        (A.OFFER, A.WITHDRAWN, USER),
    ],
)

#: Materials may only be added/edited while nothing has been approved.
EDITABLE_APPLICATION_STATES = frozenset({A.MATERIALS_PENDING, A.READY_FOR_REVIEW})


def approval_status(status: ApplicationStatus) -> ApprovalStatus:
    """Derived approval view (never stored, so it can't disagree with `status`)."""
    if status in {A.MATERIALS_PENDING, A.READY_FOR_REVIEW}:
        return ApprovalStatus.PENDING
    if status in {A.SAVED_FOR_LATER, A.SKIPPED}:
        return ApprovalStatus.DEFERRED
    if status == A.USER_REJECTED:
        return ApprovalStatus.REJECTED
    return ApprovalStatus.APPROVED


OM = OutreachMessageStatus
#: Cold email lifecycle. Invariants (tested): APPROVED only by USER; SENT only from
#: APPROVED; a message that failed the quality gate (NEEDS_REWORK) can never be approved.
OUTREACH_MESSAGE_MACHINE: StateMachine[OutreachMessageStatus] = StateMachine(
    "outreach_message",
    OutreachMessageStatus,
    initial=[OM.DRAFT],
    edges=[
        (OM.DRAFT, OM.READY_FOR_REVIEW, SYSTEM),  # passed the quality gate
        (OM.DRAFT, OM.NEEDS_REWORK, SYSTEM),  # failed it
        (OM.DRAFT, OM.CANCELLED, ANYONE),
        (OM.NEEDS_REWORK, OM.DRAFT, ANYONE),  # edited / regenerated
        (OM.NEEDS_REWORK, OM.CANCELLED, ANYONE),
        (OM.READY_FOR_REVIEW, OM.APPROVED, USER),
        (OM.READY_FOR_REVIEW, OM.DRAFT, USER),  # you edit it -> re-checked
        (OM.READY_FOR_REVIEW, OM.CANCELLED, ANYONE),
        (OM.APPROVED, OM.READY_FOR_REVIEW, USER),  # revoke
        (OM.APPROVED, OM.SENT, ANYONE),  # sender after your approval, or you sent it yourself
        (OM.APPROVED, OM.CANCELLED, ANYONE),  # e.g. they replied before a follow-up went out
    ],
)
