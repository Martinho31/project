"""Transitions the TENTATIVE Assignment rows run_dispatch_cycle already wrote
into the real operational plan. This is the only place assignments.state
moves from TENTATIVE to COMMITTED — see dispatch.live's package docstring."""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import AssignmentState, LoadStatus
from dispatch.db.models.loads import Load


def commit_covered_assignments(
    session: Session, organization_id: int, assignments_by_load: dict[int, int], now: datetime
) -> list[Assignment]:
    """For each load_id -> power_unit_id pair (a CycleResult.assignments dict),
    finds the TENTATIVE Assignment run_dispatch_cycle wrote for it, commits it,
    and marks the Load covered so build_demand stops considering it. Scoped
    to organization_id throughout — never touches another tenant's rows.

    Nothing in the schema enforces at-most-one-TENTATIVE-per-load (see
    final-review finding C3, deliberately not fixed with a DB constraint
    here). The pre-existing, unmodified shadow/runner.py::run_forever writes
    a fresh TENTATIVE Assignment every cycle tick and never commits any of
    them, so a load sitting NEW across multiple shadow-mode ticks — or across
    more than one failed/partial live-agent run — can accumulate orphaned
    TENTATIVE rows before this function ever runs against it. The lookup
    below still finds and commits *today's* fresh row by the exact
    (organization_id, load_id, power_unit_id) triple run_dispatch_cycle just
    wrote earlier in this same call chain, so .one() is still correct there.
    The cleanup step afterward cancels any other TENTATIVE rows left over for
    the same load — orphan cleanup, not defensive paranoia."""
    committed: list[Assignment] = []
    for load_id, power_unit_id in assignments_by_load.items():
        assignment = session.scalars(
            select(Assignment).where(
                Assignment.organization_id == organization_id,
                Assignment.load_id == load_id,
                Assignment.power_unit_id == power_unit_id,
                Assignment.state == AssignmentState.TENTATIVE,
            )
        ).one()
        assignment.state = AssignmentState.COMMITTED
        assignment.committed_at = now

        load = session.scalars(
            select(Load).where(Load.id == load_id, Load.organization_id == organization_id)
        ).one()
        load.status = LoadStatus.COVERED

        orphans = session.scalars(
            select(Assignment).where(
                Assignment.organization_id == organization_id,
                Assignment.load_id == load_id,
                Assignment.state == AssignmentState.TENTATIVE,
                Assignment.id != assignment.id,
            )
        ).all()
        for orphan in orphans:
            orphan.state = AssignmentState.CANCELLED

        committed.append(assignment)

    session.commit()
    return committed
