"""Runs the dispatch cycle on a schedule and persists results (Milestone 5).
Shadow mode only: this changes nothing operationally, it just calls
run_dispatch_cycle repeatedly on Settings.cycle_interval_seconds — dispatchers
keep working exactly as before while dispatch_decisions accumulates the
dataset shadow mode exists to produce.

Multi-tenant: iterates all organizations in one process each tick (resolved
open question in the multi-tenancy design spec — per-tenant runner processes
were considered and explicitly deferred as unnecessary complexity for now).
Each tenant's cycle runs in its own session/transaction, and a tenant whose
cycle raises is logged and skipped rather than aborting the whole tick — a
direct consequence of one process now serving every tenant: without this, one
broken tenant would silently stop every other tenant's shadow-mode data from
accumulating too.
"""
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import DispatchRunMode
from dispatch.db.models.tenancy import Organization
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import CycleResult, run_dispatch_cycle


def run_one_tick(
    session_factory,
    route_provider: RouteProvider,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> list[CycleResult]:
    """Runs one dispatch cycle for every organization that currently exists,
    in id order, each in its own session so one tenant's cycle can't see or
    be rolled back by another's. Returns the CycleResult for every tenant
    whose cycle succeeded; a tenant whose cycle raises is logged and
    skipped, not allowed to abort the rest of the tick."""
    with session_factory() as session:
        organization_ids = session.scalars(select(Organization.id).order_by(Organization.id)).all()

    results: list[CycleResult] = []
    for organization_id in organization_ids:
        with session_factory() as session:
            try:
                result = run_dispatch_cycle(
                    session, organization_id, route_provider, now=datetime.now(timezone.utc),
                    horizon_hours=horizon_hours, weights=weights, mode=DispatchRunMode.SHADOW,
                )
            except Exception as exc:  # noqa: BLE001 — one tenant's failure must not stop the others
                print(f"[{datetime.now(timezone.utc).isoformat()}] organization {organization_id} cycle FAILED: {exc}")
                continue
            print(
                f"[{datetime.now(timezone.utc).isoformat()}] org {organization_id} run {result.run_id}: "
                f"{result.n_units} units, {result.n_loads} loads, "
                f"{len(result.assignments)} covered, {result.solver_ms}ms"
            )
            results.append(result)
    return results


def run_forever(
    session_factory,
    route_provider: RouteProvider,
    interval_seconds: int = 60,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> None:
    while True:
        run_one_tick(session_factory, route_provider, horizon_hours=horizon_hours, weights=weights)
        time.sleep(interval_seconds)
