"""Milestone 4 gate: solver latency under 2 seconds at 150 units x 500 loads
on seed data. Reports p50 and p99 across repeated trials.

Measures exactly the "solver" work — feasibility+cost for every pair, then
the min-cost flow solve — not the one-time DB fetch (build_supply/
build_demand) or persistence (dispatch_runs/dispatch_decisions writes),
which is why this calls the pieces directly instead of run_dispatch_cycle:
committing fresh TENTATIVE assignments on every trial would change what
counts as "active supply" on the next trial and pollute the benchmark.

Usage: seed 150 units / 500 loads first, e.g.:
    python -m dispatch.seed.generate --days 1 --loads-per-day 500 --power-units 150
    python scripts/solver_latency_benchmark.py
"""
import statistics
import time
from datetime import datetime, timedelta, timezone

from dispatch.cost.config import CostWeights
from dispatch.db.base import SessionLocal
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.seed.generate import DEFAULT_ORGANIZATION_NAME, get_or_create_organization
from dispatch.solver.demand import build_demand
from dispatch.solver.feasibility import build_internal_trip_stops
from dispatch.solver.matching import solve_assignment
from dispatch.solver.parallel import evaluate_all_pairs
from dispatch.solver.supply import build_supply

N_TRIALS = 5
HORIZON_HOURS = 12


def run_once(session, supply_units, demand_loads, route_provider, weights, now) -> int:
    start = time.perf_counter()

    internal_stops_by_load = {dl.load_id: build_internal_trip_stops(dl, route_provider) for dl in demand_loads}
    # max_workers=1: a multiprocessing pool was tried and measured SLOWER at
    # this scale on Windows (spawn cost + pickling shared data exceeds the
    # parallelism benefit) — see docs/DECISIONS.md.
    evaluations = evaluate_all_pairs(supply_units, demand_loads, internal_stops_by_load, route_provider, weights, now, max_workers=1)
    pair_costs = {(e.power_unit_id, e.load_id): e.cost_cents for e in evaluations if e.feasible}
    uncovered_costs = {dl.load_id: dl.purchased_transport_cost_cents for dl in demand_loads}

    solve_assignment(
        supply_ids=[su.power_unit_id for su in supply_units],
        demand_ids=[dl.load_id for dl in demand_loads],
        pair_costs_cents=pair_costs,
        uncovered_cost_cents=uncovered_costs,
    )

    return round((time.perf_counter() - start) * 1000)


def main() -> None:
    now = datetime.now(timezone.utc)
    weights = CostWeights()
    route_provider = CachedRouteProvider(StubRouteProvider())

    with SessionLocal() as session:
        organization = get_or_create_organization(session, DEFAULT_ORGANIZATION_NAME)
        organization_id = organization.id
        session.commit()

        supply_units = build_supply(session, organization_id, now, now + timedelta(hours=HORIZON_HOURS))
        demand_loads = build_demand(session, organization_id, now, now + timedelta(hours=HORIZON_HOURS))

        print(f"supply units: {len(supply_units)}, demand loads: {len(demand_loads)}")
        if len(supply_units) < 100 or len(demand_loads) < 400:
            print("WARNING: seed data doesn't match the 150x500 gate scenario — reseed first.")

        latencies_ms = [run_once(session, supply_units, demand_loads, route_provider, weights, now) for _ in range(N_TRIALS)]

    latencies_ms.sort()
    p50 = statistics.median(latencies_ms)
    p99_index = min(len(latencies_ms) - 1, round(0.99 * (len(latencies_ms) - 1)))
    p99 = latencies_ms[p99_index]

    print(f"trials: {N_TRIALS}")
    print(f"min={latencies_ms[0]}ms  p50={p50}ms  p99={p99}ms  max={latencies_ms[-1]}ms")
    print(f"gate (< 2000ms): {'PASS' if p99 < 2000 else 'FAIL'}")


if __name__ == "__main__":
    main()
