from __future__ import annotations

import itertools
from collections import deque

import pytest

from jobpilot.domain.enums import Actor, ApplicationStatus, ApprovalStatus, JobStatus
from jobpilot.domain.errors import ActorNotPermitted, IllegalTransition
from jobpilot.domain.state_machine import (
    APPLICATION_MACHINE,
    JOB_MACHINE,
    StateMachine,
    approval_status,
)

A = ApplicationStatus


def test_exhaustive_application_table() -> None:
    """Every (from, to, actor) triple behaves exactly as the table says."""
    for src, dst, actor in itertools.product(A, A, Actor):
        allowed = APPLICATION_MACHINE.actors_for(src, dst)
        if actor in allowed:
            APPLICATION_MACHINE.check(src, dst, actor)
        elif allowed:
            with pytest.raises(ActorNotPermitted):
                APPLICATION_MACHINE.check(src, dst, actor)
        else:
            with pytest.raises(IllegalTransition):
                APPLICATION_MACHINE.check(src, dst, actor)


def test_every_edge_into_approved_is_user_only() -> None:
    into = [e for e in APPLICATION_MACHINE.edges() if e.target == A.APPROVED]
    assert into
    assert all(e.actors == frozenset({Actor.USER}) for e in into)


def test_submitted_is_user_only() -> None:
    into = [e for e in APPLICATION_MACHINE.edges() if e.target == A.SUBMITTED]
    assert into
    assert all(e.actors == frozenset({Actor.USER}) for e in into)


def test_system_can_never_reach_submitted() -> None:
    """Following only SYSTEM-permitted edges, SUBMITTED is unreachable from anywhere."""
    for start in A:
        seen, queue = {start}, deque([start])
        while queue:
            state = queue.popleft()
            for e in APPLICATION_MACHINE.edges():
                if e.source == state and Actor.SYSTEM in e.actors and e.target not in seen:
                    seen.add(e.target)
                    queue.append(e.target)
        assert A.SUBMITTED not in seen or start == A.SUBMITTED, start
        assert A.APPROVED not in seen or start == A.APPROVED, start


def test_submitted_only_reachable_through_approved() -> None:
    """Remove APPROVED from the graph: SUBMITTED becomes unreachable from the start."""
    seen = set(APPLICATION_MACHINE.initial)
    queue = deque(seen)
    while queue:
        state = queue.popleft()
        for nxt in APPLICATION_MACHINE.targets(state):
            if nxt != A.APPROVED and nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    assert A.SUBMITTED not in seen


def test_your_sketch_is_a_valid_path() -> None:
    path = [
        A.MATERIALS_PENDING,
        A.READY_FOR_REVIEW,
        A.APPROVED,
        A.APPLICATION_OPENED,
        A.SUBMITTED,
        A.EMPLOYER_REJECTED,
    ]
    for src, dst in itertools.pairwise(path):
        APPLICATION_MACHINE.check(src, dst, Actor.USER)
    APPLICATION_MACHINE.check(A.SUBMITTED, A.WITHDRAWN, Actor.USER)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (A.MATERIALS_PENDING, A.APPROVED),
        (A.MATERIALS_PENDING, A.SUBMITTED),
        (A.READY_FOR_REVIEW, A.SUBMITTED),
        (A.READY_FOR_REVIEW, A.APPLICATION_OPENED),
        (A.USER_REJECTED, A.APPROVED),
        (A.SUBMITTED, A.APPROVED),
        (A.WITHDRAWN, A.READY_FOR_REVIEW),
    ],
)
def test_illegal_shortcuts(src: ApplicationStatus, dst: ApplicationStatus) -> None:
    with pytest.raises(IllegalTransition):
        APPLICATION_MACHINE.check(src, dst, Actor.USER)


def test_creation_only_in_initial_state() -> None:
    APPLICATION_MACHINE.check(None, A.MATERIALS_PENDING, Actor.SYSTEM)
    with pytest.raises(IllegalTransition):
        APPLICATION_MACHINE.check(None, A.APPROVED, Actor.USER)


def test_terminal_states() -> None:
    terminal = {s for s in A if APPLICATION_MACHINE.is_terminal(s)}
    assert terminal == {A.USER_REJECTED, A.EMPLOYER_REJECTED, A.WITHDRAWN}


def test_every_state_is_reachable() -> None:
    for machine in (APPLICATION_MACHINE, JOB_MACHINE):
        seen = set(machine.initial)
        queue = deque(seen)
        while queue:
            state = queue.popleft()
            for nxt in machine.targets(state):
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        assert seen == set(machine.states), machine.name


def test_job_machine() -> None:
    JOB_MACHINE.check(JobStatus.DISCOVERED, JobStatus.SCREENED, Actor.SYSTEM)
    with pytest.raises(ActorNotPermitted):
        JOB_MACHINE.check(JobStatus.DISCOVERED, JobStatus.SCREENED, Actor.USER)
    with pytest.raises(ActorNotPermitted):
        JOB_MACHINE.check(JobStatus.DISMISSED, JobStatus.SHORTLISTED, Actor.SYSTEM)
    with pytest.raises(IllegalTransition):
        JOB_MACHINE.check(JobStatus.DISCOVERED, JobStatus.SHORTLISTED, Actor.SYSTEM)


def test_machine_rejects_bad_definitions() -> None:
    with pytest.raises(ValueError, match="self-loop"):
        StateMachine(
            "x",
            JobStatus,
            [JobStatus.DISCOVERED],
            [(JobStatus.DISCOVERED, JobStatus.DISCOVERED, frozenset({Actor.USER}))],
        )
    with pytest.raises(ValueError, match="no permitted actor"):
        StateMachine(
            "x",
            JobStatus,
            [JobStatus.DISCOVERED],
            [(JobStatus.DISCOVERED, JobStatus.SCREENED, frozenset())],
        )


def test_approval_status_is_derived() -> None:
    assert approval_status(A.READY_FOR_REVIEW) == ApprovalStatus.PENDING
    assert approval_status(A.SAVED_FOR_LATER) == ApprovalStatus.DEFERRED
    assert approval_status(A.USER_REJECTED) == ApprovalStatus.REJECTED
    assert approval_status(A.SUBMITTED) == ApprovalStatus.APPROVED
