"""Replay mode (Milestone 5): reprocess a historical day (or week) from
stored state — the same dispatch cycle the live runner would have executed,
useful for backtesting the solver against days whose real dispatcher
decisions are already known.
"""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import DispatchRunMode
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import CycleResult, run_dispatch_cycle


def replay_day(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    day: date,
    cycles_per_day: int = 1,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> list[CycleResult]:
    day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    interval = timedelta(hours=24 / cycles_per_day)
    results = []
    for i in range(cycles_per_day):
        now = day_start + i * interval
        results.append(
            run_dispatch_cycle(
                session, organization_id, route_provider, now=now, horizon_hours=horizon_hours,
                weights=weights, mode=DispatchRunMode.SHADOW,
            )
        )
    return results


def replay_week(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    start_day: date,
    cycles_per_day: int = 1,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> list[CycleResult]:
    results = []
    for i in range(7):
        results.extend(
            replay_day(
                session, organization_id, route_provider, start_day + timedelta(days=i), cycles_per_day,
                horizon_hours, weights,
            )
        )
    return results
