"""The backlog sweep: re-runs the live cycle for any organization that still
has an uncovered load, on a schedule (api/dispatch_sweep.py's Vercel Cron).
This is the fallback for the one thing that isn't a real DB event — driver
availability, computed live from HOS clocks, not a column change (see the
spec's Architecture section). Mirrors shadow/runner.py's one-session-per-org,
catch-and-continue shape."""
from datetime import datetime

from sqlalchemy import select

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import LoadStatus, TriggerReason
from dispatch.db.models.loads import Load
from dispatch.live.agent import LiveCycleResult, run_live_cycle
from dispatch.routing.provider import RouteProvider


def run_backlog_sweep(
    session_factory, route_provider: RouteProvider, now: datetime, weights: CostWeights | None = None
) -> list[LiveCycleResult]:
    with session_factory() as session:
        organization_ids = session.scalars(
            select(Load.organization_id).distinct().where(Load.status == LoadStatus.NEW)
        ).all()

    results: list[LiveCycleResult] = []
    for organization_id in organization_ids:
        with session_factory() as session:
            try:
                result = run_live_cycle(
                    session, organization_id, route_provider, now=now,
                    trigger_reason=TriggerReason.BACKLOG_SWEEP, weights=weights,
                )
            except Exception as exc:  # noqa: BLE001 — one tenant's failure must not stop the others
                print(f"[{now.isoformat()}] backlog sweep for organization {organization_id} FAILED: {exc}")
                continue
            results.append(result)
    return results
