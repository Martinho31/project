"""The dispatch cycle (architecture §2): supply + demand -> feasibility/cost
for every pair -> min-cost flow -> log everything. Read-only with respect to
operations (invariant 7) — writes only dispatch_runs/dispatch_decisions and
TENTATIVE assignments, which nothing operational acts on; shadow mode changes
nothing else.

Plan stability (§6.3) and holds (§7) are explicitly out of scope for the MVP:
nothing here is ever committed, so nothing can churn.
TODO(v1): plan-stability switching penalty for COMMITTED assignments, §6.3.
TODO(v1): TTL holds + reaper + idempotency keys for OFFERED assignments, §7.
"""
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.assignments import Assignment
from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import AssignmentState, DispatchRunMode, TriggerReason
from dispatch.routing.provider import RouteProvider
from dispatch.solver.demand import build_demand
from dispatch.solver.feasibility import build_internal_trip_stops
from dispatch.solver.matching import solve_assignment
from dispatch.solver.parallel import evaluate_all_pairs
from dispatch.solver.supply import build_supply


@dataclass(frozen=True)
class CycleResult:
    run_id: int
    n_units: int
    n_loads: int
    solver_ms: int
    total_cost_cents: int
    assignments: dict[int, int]  # load_id -> power_unit_id


def run_dispatch_cycle(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    now: datetime,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
    home_time_hard_cutoff_hours: int = 24,
    mode: DispatchRunMode = DispatchRunMode.SHADOW,
    max_workers: int = 1,
    trigger_reason: TriggerReason = TriggerReason.NEW_LOAD,
) -> CycleResult:
    weights = weights or CostWeights()
    horizon_end = now + timedelta(hours=horizon_hours)

    supply_units = build_supply(session, organization_id, now, horizon_end)
    demand_loads = build_demand(session, organization_id, now, horizon_end)

    start = time.perf_counter()

    # Each load's own internal (non-deadhead) legs don't depend on which
    # truck is being considered — computed once per load here rather than
    # once per (truck, load) pair inside evaluate_pair (see
    # build_internal_trip_stops' docstring; this is what keeps 150x500
    # pairs under the latency gate instead of repeating ~150x redundant work).
    internal_stops_by_load = {dl.load_id: build_internal_trip_stops(dl, route_provider) for dl in demand_loads}

    evaluations = evaluate_all_pairs(
        supply_units, demand_loads, internal_stops_by_load, route_provider, weights, now,
        home_time_hard_cutoff_hours, max_workers=max_workers,
    )

    pair_costs = {(e.power_unit_id, e.load_id): e.cost_cents for e in evaluations if e.feasible}
    uncovered_costs = {dl.load_id: dl.purchased_transport_cost_cents for dl in demand_loads}

    result = solve_assignment(
        supply_ids=[su.power_unit_id for su in supply_units],
        demand_ids=[dl.load_id for dl in demand_loads],
        pair_costs_cents=pair_costs,
        uncovered_cost_cents=uncovered_costs,
    )

    solver_ms = round((time.perf_counter() - start) * 1000)

    run = DispatchRun(
        organization_id=organization_id, ran_at=now, horizon_end=horizon_end, n_units=len(supply_units),
        n_loads=len(demand_loads), solver_ms=solver_ms, total_cost_cents=result.total_cost_cents, mode=mode,
        trigger_reason=trigger_reason,
    )
    session.add(run)
    session.flush()

    chosen_pairs = {(pu_id, load_id) for load_id, pu_id in result.assignments.items()}
    for e in evaluations:
        session.add(
            DispatchDecision(
                organization_id=organization_id, run_id=run.id, load_id=e.load_id, power_unit_id=e.power_unit_id,
                feasible=e.feasible, infeasibility_reason=e.infeasibility_reason, cost_cents=e.cost_cents,
                cost_breakdown=e.cost_breakdown, chosen=(e.power_unit_id, e.load_id) in chosen_pairs,
                deadhead_miles=e.deadhead_miles, loaded_miles=e.loaded_miles,
            )
        )

    for load_id, power_unit_id in result.assignments.items():
        pair_cost = pair_costs[(power_unit_id, load_id)]
        session.add(
            Assignment(
                organization_id=organization_id, load_id=load_id, power_unit_id=power_unit_id,
                state=AssignmentState.TENTATIVE, planned_cost_cents=pair_cost, created_by="SOLVER", created_at=now,
            )
        )

    session.commit()

    return CycleResult(
        run_id=run.id, n_units=len(supply_units), n_loads=len(demand_loads), solver_ms=solver_ms,
        total_cost_cents=result.total_cost_cents, assignments=dict(result.assignments),
    )
