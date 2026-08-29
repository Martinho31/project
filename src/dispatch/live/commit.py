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
    to organization_id throughout — never touches another tenant's rows."""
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

        committed.append(assignment)

    session.commit()
    return committed
