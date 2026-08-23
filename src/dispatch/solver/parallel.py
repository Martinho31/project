"""Parallel pair evaluation. Feasibility+cost for a (truck, load) pair is
independent of every other pair, and it's the dominant cost at dispatch-cycle
scale (150 units x 500 loads = up to 75,000 HOS simulations per cycle).
Architecture §13 already calls for the solver to run in its own isolated
process so a slow solve can't stall the API; this extends that to a worker
pool for the embarrassingly-parallel evaluation step specifically. The
min-cost-flow solve itself stays single-process — OR-Tools already solves
graphs this size in single-digit milliseconds (architecture §6.1).

Workers receive the shared, read-only data (demand loads, precomputed
internal legs, route provider, weights) exactly once via the pool's
`initializer`, not on every task — profiling showed re-pickling ~500 loads'
worth of nested stop data and a growing route-cache dict on every call made
a fresh-per-call approach slower than sequential, not faster.
"""
import os
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

from dispatch.cost.config import CostWeights
from dispatch.hos.types import TripStop
from dispatch.routing.provider import RouteProvider
from dispatch.solver.feasibility import evaluate_pair
from dispatch.solver.types import DemandLoad, PairEvaluation, SupplyUnit

_worker_context: dict = {}


def _init_worker(
    demand_loads: list[DemandLoad],
    internal_stops_by_load: dict[int, list[TripStop] | None],
    route_provider: RouteProvider,
    weights: CostWeights,
    home_time_hard_cutoff_hours: int,
) -> None:
    _worker_context["demand_loads"] = demand_loads
    _worker_context["internal_stops_by_load"] = internal_stops_by_load
    _worker_context["route_provider"] = route_provider
    _worker_context["weights"] = weights
    _worker_context["home_time_hard_cutoff_hours"] = home_time_hard_cutoff_hours


def _evaluate_chunk_using_worker_context(args: tuple[list[SupplyUnit], datetime]) -> list[PairEvaluation]:
    supply_chunk, now = args
    ctx = _worker_context
    return [
        evaluate_pair(
            su, dl, ctx["route_provider"], ctx["weights"], now, ctx["home_time_hard_cutoff_hours"],
            internal_trip_stops=ctx["internal_stops_by_load"][dl.load_id],
        )
        for su in supply_chunk
        for dl in ctx["demand_loads"]
    ]


def _evaluate_chunk_standalone(args) -> list[PairEvaluation]:
    supply_chunk, demand_loads, internal_stops_by_load, route_provider, weights, now, cutoff = args
    return [
        evaluate_pair(
            su, dl, route_provider, weights, now, cutoff, internal_trip_stops=internal_stops_by_load[dl.load_id]
        )
        for su in supply_chunk
        for dl in demand_loads
    ]


def evaluate_all_pairs(
    supply_units: list[SupplyUnit],
    demand_loads: list[DemandLoad],
    internal_stops_by_load: dict[int, list[TripStop] | None],
    route_provider: RouteProvider,
    weights: CostWeights,
    now: datetime,
    home_time_hard_cutoff_hours: int = 24,
    max_workers: int | None = None,
) -> list[PairEvaluation]:
    """Sequential below `max_workers` supply units (not worth process-pool
    dispatch overhead) or when max_workers resolves to 1. Otherwise spins up
    a pool for this call, seeds every worker once (via `initializer`) with
    the shared read-only data, and only ships each worker's small supply
    chunk + `now` per task."""
    worker_count = max_workers if max_workers is not None else (os.cpu_count() or 1)

    if worker_count <= 1 or len(supply_units) < worker_count:
        return _evaluate_chunk_standalone(
            (supply_units, demand_loads, internal_stops_by_load, route_provider, weights, now, home_time_hard_cutoff_hours)
        )

    chunk_size = (len(supply_units) + worker_count - 1) // worker_count
    chunks = [supply_units[i : i + chunk_size] for i in range(0, len(supply_units), chunk_size)]
    tasks = [(chunk, now) for chunk in chunks]

    results: list[PairEvaluation] = []
    with ProcessPoolExecutor(
        max_workers=worker_count,
        initializer=_init_worker,
        initargs=(demand_loads, internal_stops_by_load, route_provider, weights, home_time_hard_cutoff_hours),
    ) as executor:
        for chunk_result in executor.map(_evaluate_chunk_using_worker_context, tasks):
            results.extend(chunk_result)
    return results
