"""The live-agent entrypoint: run_dispatch_cycle -> commit covered loads ->
email their drivers. This is what api/dispatch_agent.py (the new-load
webhook) and dispatch.live.sweep (the backlog sweep) both call — see the
spec's Architecture section for why both funnel through here rather than
duplicating the commit+notify logic."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.assets import Driver, PowerUnit
from dispatch.db.models.enums import DispatchRunMode, TriggerReason
from dispatch.db.models.loads import Load
from dispatch.live.commit import commit_covered_assignments
from dispatch.live.notify import send_assignment_email
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import run_dispatch_cycle
from dispatch.solver.demand import build_demand


@dataclass(frozen=True)
class LiveCycleResult:
    run_id: int
    committed_assignments: list  # list[Assignment]
    uncovered_load_ids: list[int]
    notified_load_ids: list[int]
    notify_failed_load_ids: list[int]


def run_live_cycle(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    now: datetime,
    trigger_reason: TriggerReason,
    weights: CostWeights | None = None,
    horizon_hours: int = 12,
) -> LiveCycleResult:
    cycle_result = run_dispatch_cycle(
        session, organization_id, route_provider, now, horizon_hours=horizon_hours, weights=weights,
        mode=DispatchRunMode.AUTO, trigger_reason=trigger_reason,
    )

    committed = commit_covered_assignments(session, organization_id, cycle_result.assignments, now)

    # Re-derive "still uncovered" from build_demand rather than from this
    # run's DispatchDecision rows: DispatchDecision only gets a row per
    # (power_unit, load) pair actually evaluated (see evaluate_all_pairs),
    # so a load with zero supply candidates -- e.g. no power units in the
    # org at all -- gets no DispatchDecision row even though it was part of
    # this cycle's demand. build_demand's own status == NEW filter already
    # excludes whatever commit_covered_assignments just marked COVERED
    # above, so no separate diff against the committed set is needed.
    horizon_end = now + timedelta(hours=horizon_hours)
    uncovered_load_ids = sorted(dl.load_id for dl in build_demand(session, organization_id, now, horizon_end))

    notified_load_ids: list[int] = []
    notify_failed_load_ids: list[int] = []
    for assignment in committed:
        # Explicit organization_id filters here (rather than a bare
        # session.get by PK) are belt-and-suspenders, not load-bearing:
        # `assignment` already came out of commit_covered_assignments'
        # org-scoped query, so its load_id/power_unit_id are already known
        # to belong to organization_id. Kept explicit anyway to match this
        # file's otherwise-consistent scoping style.
        load = session.scalars(
            select(Load).where(Load.id == assignment.load_id, Load.organization_id == organization_id)
        ).one()
        power_unit = session.scalars(
            select(PowerUnit).where(
                PowerUnit.id == assignment.power_unit_id, PowerUnit.organization_id == organization_id
            )
        ).one()
        drivers = session.scalars(
            select(Driver).where(Driver.id.in_(power_unit.driver_ids), Driver.organization_id == organization_id)
        ).all()
        emails = [d.email for d in drivers if d.email]
        if send_assignment_email(emails, load, assignment):
            notified_load_ids.append(load.id)
        else:
            notify_failed_load_ids.append(load.id)

    return LiveCycleResult(
        run_id=cycle_result.run_id,
        committed_assignments=committed,
        uncovered_load_ids=uncovered_load_ids,
        notified_load_ids=notified_load_ids,
        notify_failed_load_ids=notify_failed_load_ids,
    )
