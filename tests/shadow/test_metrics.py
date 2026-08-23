"""Architecture §12 reporting metrics: infeasibility rate by reason,
coverage rate, projected empty-mile %, solver latency."""
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason
from dispatch.shadow.metrics import (
    build_run_metrics,
    coverage_rate,
    infeasibility_rate_by_reason,
    projected_empty_mile_pct,
    solver_latency_ms,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_run(session, n_units=2, n_loads=2, solver_ms=42):
    run = DispatchRun(
        ran_at=NOW, horizon_end=NOW, n_units=n_units, n_loads=n_loads,
        solver_ms=solver_ms, total_cost_cents=0, mode=DispatchRunMode.SHADOW,
    )
    session.add(run)
    session.flush()
    return run


def test_infeasibility_rate_by_reason_groups_and_normalizes_by_total_decisions(sqlite_session):
    run = _make_run(sqlite_session)
    session = sqlite_session
    session.add(DispatchDecision(run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True))
    session.add(DispatchDecision(run_id=run.id, load_id=1, power_unit_id=2, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.add(DispatchDecision(run_id=run.id, load_id=2, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.add(DispatchDecision(run_id=run.id, load_id=2, power_unit_id=2, feasible=False, infeasibility_reason=InfeasibilityReason.WEIGHT_LENGTH, chosen=False))
    session.commit()

    rates = infeasibility_rate_by_reason(session, run.id)

    assert rates == {"ENDORSEMENT": 2 / 4, "WEIGHT_LENGTH": 1 / 4}


def test_infeasibility_rate_is_empty_when_no_decisions_logged(sqlite_session):
    run = _make_run(sqlite_session)
    assert infeasibility_rate_by_reason(sqlite_session, run.id) == {}


def test_coverage_rate_is_distinct_covered_loads_over_total_loads_on_the_run(sqlite_session):
    run = _make_run(sqlite_session, n_loads=2)
    session = sqlite_session
    session.add(DispatchDecision(run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True))
    session.add(DispatchDecision(run_id=run.id, load_id=2, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.commit()

    assert coverage_rate(session, run.id) == 1 / 2


def test_projected_empty_mile_pct_uses_only_chosen_decisions(sqlite_session):
    run = _make_run(sqlite_session)
    session = sqlite_session
    session.add(DispatchDecision(run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=20.0, loaded_miles=80.0))
    session.add(DispatchDecision(run_id=run.id, load_id=1, power_unit_id=2, feasible=True, cost_cents=999, cost_breakdown={"a": 999}, chosen=False, deadhead_miles=500.0, loaded_miles=1.0))
    session.commit()

    pct = projected_empty_mile_pct(session, run.id)

    assert pct == 20.0 / 100.0  # only the chosen row counts, not the unchosen alternative


def test_projected_empty_mile_pct_is_none_when_nothing_was_chosen(sqlite_session):
    run = _make_run(sqlite_session)
    assert projected_empty_mile_pct(sqlite_session, run.id) is None


def test_solver_latency_ms_reads_from_the_run_row(sqlite_session):
    run = _make_run(sqlite_session, solver_ms=1234)
    assert solver_latency_ms(sqlite_session, run.id) == 1234


def test_build_run_metrics_assembles_all_four(sqlite_session):
    run = _make_run(sqlite_session, n_loads=1, solver_ms=99)
    sqlite_session.add(DispatchDecision(run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=10.0, loaded_miles=90.0))
    sqlite_session.commit()

    metrics = build_run_metrics(sqlite_session, run.id)

    assert metrics.run_id == run.id
    assert metrics.coverage_rate == 1.0
    assert metrics.empty_mile_pct == 0.1
    assert metrics.solver_ms == 99
    assert metrics.infeasibility_rate_by_reason == {}
