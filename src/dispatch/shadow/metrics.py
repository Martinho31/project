"""Read-only reporting for architecture §12's metrics. Implemented as query
functions rather than literal SQL VIEW objects — same information, no extra
migration, and easier to unit test; revisit as real DB views if a BI tool
needs to query them directly later.
"""
from dataclasses import dataclass

from sqlalchemy import func
from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchDecision, DispatchRun


def infeasibility_rate_by_reason(session: Session, organization_id: int, run_id: int) -> dict[str, float]:
    """The most valuable early-weeks number (architecture §12): if reasons
    cluster on one value, that tells you something concrete to go fix."""
    rows = (
        session.query(DispatchDecision.infeasibility_reason, func.count())
        .filter(
            DispatchDecision.organization_id == organization_id, DispatchDecision.run_id == run_id,
            DispatchDecision.feasible.is_(False),
        )
        .group_by(DispatchDecision.infeasibility_reason)
        .all()
    )
    total = (
        session.query(func.count())
        .filter(DispatchDecision.organization_id == organization_id, DispatchDecision.run_id == run_id)
        .scalar()
        or 0
    )
    if total == 0:
        return {}
    return {reason.value: count / total for reason, count in rows}


def coverage_rate(session: Session, organization_id: int, run_id: int) -> float | None:
    total_loads = (
        session.query(DispatchRun.n_loads)
        .filter(DispatchRun.organization_id == organization_id, DispatchRun.id == run_id)
        .scalar()
    )
    if total_loads is None:
        # No DispatchRun row for this (organization_id, run_id) pair — either
        # the run doesn't exist, or it belongs to a different organization.
        # Don't fabricate 100% coverage for data we can't see (Finding 2).
        return None
    if total_loads == 0:
        return 1.0
    covered = (
        session.query(func.count(func.distinct(DispatchDecision.load_id)))
        .filter(
            DispatchDecision.organization_id == organization_id, DispatchDecision.run_id == run_id,
            DispatchDecision.chosen.is_(True),
        )
        .scalar()
        or 0
    )
    return covered / total_loads


def projected_empty_mile_pct(session: Session, organization_id: int, run_id: int) -> float | None:
    chosen = (
        session.query(DispatchDecision)
        .filter_by(organization_id=organization_id, run_id=run_id, chosen=True)
        .all()
    )
    total_deadhead = sum(d.deadhead_miles or 0 for d in chosen)
    total_miles = sum((d.deadhead_miles or 0) + (d.loaded_miles or 0) for d in chosen)
    if total_miles == 0:
        return None
    return total_deadhead / total_miles


def solver_latency_ms(session: Session, organization_id: int, run_id: int) -> int | None:
    return (
        session.query(DispatchRun.solver_ms)
        .filter(DispatchRun.organization_id == organization_id, DispatchRun.id == run_id)
        .scalar()
    )


@dataclass(frozen=True)
class RunMetrics:
    run_id: int
    coverage_rate: float | None
    empty_mile_pct: float | None
    solver_ms: int | None
    infeasibility_rate_by_reason: dict[str, float]


def build_run_metrics(session: Session, organization_id: int, run_id: int) -> RunMetrics:
    return RunMetrics(
        run_id=run_id,
        coverage_rate=coverage_rate(session, organization_id, run_id),
        empty_mile_pct=projected_empty_mile_pct(session, organization_id, run_id),
        solver_ms=solver_latency_ms(session, organization_id, run_id),
        infeasibility_rate_by_reason=infeasibility_rate_by_reason(session, organization_id, run_id),
    )
