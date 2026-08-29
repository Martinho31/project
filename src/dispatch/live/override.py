"""A human overriding a live assignment. Unlike shadow/overrides.py's CSV
import (a best-effort batch job that skips bad rows), this is a single
authenticated write from the dispatcher UI — a decision that doesn't belong
to the caller's organization/run/load, or isn't feasible, must raise, not be
silently dropped."""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.audit import DispatchDecision
from dispatch.db.models.enums import AssignmentState


class OverrideValidationError(Exception):
    pass


def override_assignment(
    session: Session,
    organization_id: int,
    user_id: str,
    run_id: int,
    load_id: int,
    decision_id: int,
    now: datetime,
    reason: str | None = None,
) -> Assignment:
    decision = session.get(DispatchDecision, decision_id)
    if (
        decision is None
        or decision.organization_id != organization_id
        or decision.run_id != run_id
        or decision.load_id != load_id
    ):
        raise OverrideValidationError(
            f"decision {decision_id} does not belong to organization {organization_id}, run {run_id}, load {load_id}"
        )
    if not decision.feasible:
        raise OverrideValidationError(f"decision {decision_id} is not feasible, cannot override to it")

    # Normally at most one COMMITTED assignment exists per load, but nothing
    # in the schema enforces that (see final-review finding C3, deliberately
    # not fixed with a DB constraint here) — two near-simultaneous live-agent
    # runs for the same org can both commit before either sees the other's
    # Load.status=COVERED write. .all() + loop supersedes every one found
    # instead of crashing (a plain .one_or_none() would raise
    # MultipleResultsFound) if that race is ever hit.
    current_assignments = session.scalars(
        select(Assignment).where(
            Assignment.organization_id == organization_id,
            Assignment.load_id == load_id,
            Assignment.state == AssignmentState.COMMITTED,
        )
    ).all()
    for current in current_assignments:
        current.state = AssignmentState.SUPERSEDED

    new_assignment = Assignment(
        organization_id=organization_id,
        load_id=load_id,
        power_unit_id=decision.power_unit_id,
        state=AssignmentState.COMMITTED,
        planned_cost_cents=decision.cost_cents,
        created_by=f"DISPATCHER:{user_id}",
        created_at=now,
        committed_at=now,
        override_reason=reason,
    )
    session.add(new_assignment)
    session.commit()
    return new_assignment
