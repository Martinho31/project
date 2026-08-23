"""Runs the dispatch cycle on a schedule and persists results (Milestone 5).
Shadow mode only: this changes nothing operationally, it just calls
run_dispatch_cycle repeatedly on Settings.cycle_interval_seconds — dispatchers
keep working exactly as before while dispatch_decisions accumulates the
dataset shadow mode exists to produce.
"""
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import DispatchRunMode
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import CycleResult, run_dispatch_cycle


def run_forever(
    session_factory,
    route_provider: RouteProvider,
    interval_seconds: int = 60,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> None:
    while True:
        with session_factory() as session:
            result = run_dispatch_cycle(
                session, route_provider, now=datetime.now(timezone.utc),
                horizon_hours=horizon_hours, weights=weights, mode=DispatchRunMode.SHADOW,
            )
            print(
                f"[{datetime.now(timezone.utc).isoformat()}] run {result.run_id}: "
                f"{result.n_units} units, {result.n_loads} loads, "
                f"{len(result.assignments)} covered, {result.solver_ms}ms"
            )
        time.sleep(interval_seconds)
