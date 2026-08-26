"""Overrides CSV ingest + disagreement report — Milestone 5's gate."""
import csv
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.report import build_disagreement_report

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_run(session, organization_id):
    run = DispatchRun(organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=2, n_loads=1, solver_ms=5, total_cost_cents=0, mode=DispatchRunMode.SHADOW)
    session.add(run)
    session.flush()
    return run


def test_import_overrides_csv_reads_rows_with_blank_fields_as_none(sqlite_session, org_id, tmp_path):
    run = _make_run(sqlite_session, org_id)
    csv_path = tmp_path / "overrides.csv"
    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["run_id", "load_id", "solver_unit_id", "human_unit_id", "reason_code", "notes"])
        writer.writerow([run.id, 1, 7, 12, "CUSTOMER_PREFERENCE", "customer refuses truck 7"])
        writer.writerow([run.id, 2, "", 9, "", ""])

    count = import_overrides_csv(sqlite_session, org_id, str(csv_path), NOW)

    assert count == 2
    from dispatch.db.models.audit import DispatcherOverride
    rows = sqlite_session.query(DispatcherOverride).order_by(DispatcherOverride.load_id).all()
    assert rows[0].solver_unit_id == 7 and rows[0].human_unit_id == 12
    assert rows[1].solver_unit_id is None and rows[1].human_unit_id == 9
    assert all(r.organization_id == org_id for r in rows)


def test_disagreement_report_prices_a_cheaper_human_choice_as_a_missing_constraint(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=12, feasible=True, cost_cents=30000, cost_breakdown={"x": 30000}, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_id, run.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org_id, run.id)

    assert len(report) == 1
    row = report[0]
    assert row.dollar_delta_cents == 30000 - 50000
    assert "cheaper" in row.solver_reason


def test_disagreement_report_flags_infeasible_human_choice(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=12, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, cost_cents=None, cost_breakdown=None, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_id, run.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org_id, run.id)

    assert report[0].human_cost_cents is None
    assert "infeasible" in report[0].solver_reason
    assert "ENDORSEMENT" in report[0].solver_reason


def test_disagreement_report_returns_nothing_when_organization_id_does_not_match_the_run(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run_a = _make_run(sqlite_session, org_a)
    sqlite_session.add(DispatchDecision(organization_id=org_a, run_id=run_a.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org_a, run_id=run_a.id, load_id=1, power_unit_id=12, feasible=True, cost_cents=30000, cost_breakdown={"x": 30000}, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_a, run_a.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report_wrong_org = build_disagreement_report(sqlite_session, org_b, run_a.id)
    report_right_org = build_disagreement_report(sqlite_session, org_a, run_a.id)

    assert report_wrong_org == []
    assert len(report_right_org) == 1


def csv_row_override(session, organization_id, run_id, load_id, solver_unit_id, human_unit_id):
    from dispatch.db.models.audit import DispatcherOverride
    session.add(DispatcherOverride(organization_id=organization_id, run_id=run_id, load_id=load_id, solver_unit_id=solver_unit_id, human_unit_id=human_unit_id, reason_code="TEST", notes=None, created_at=NOW))
    session.commit()
