"""dispatch.live.alternatives — ranked feasible alternatives for one load's run."""
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, TriggerReason
from dispatch.live.alternatives import ranked_alternatives

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_run(session, organization_id):
    run = DispatchRun(
        organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=3, n_loads=1,
        solver_ms=1, total_cost_cents=1, mode=DispatchRunMode.AUTO, trigger_reason=TriggerReason.NEW_LOAD,
    )
    session.add(run)
    session.commit()
    return run


def test_ranked_alternatives_excludes_the_chosen_pair_and_infeasible_pairs_sorted_by_cost(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    sqlite_session.add_all([
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, chosen=True, cost_cents=1000),
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=2, feasible=True, chosen=False, cost_cents=1200),
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=3, feasible=True, chosen=False, cost_cents=1100),
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=4, feasible=False, chosen=False, cost_cents=None),
    ])
    sqlite_session.commit()

    alternatives = ranked_alternatives(sqlite_session, org_id, run.id, load_id=1)

    assert [d.power_unit_id for d in alternatives] == [3, 2]


def test_ranked_alternatives_never_returns_another_organizations_decisions(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run_a = _make_run(sqlite_session, org_a)
    sqlite_session.add(
        DispatchDecision(organization_id=org_a, run_id=run_a.id, load_id=1, power_unit_id=1, feasible=True, chosen=False, cost_cents=1000)
    )
    sqlite_session.commit()

    # Org B has no run/decisions of its own. Calling with org_a's real
    # run_id/load_id but org_b's organization_id must return nothing, since
    # without the organization_id filter this call would incorrectly return
    # org A's data.
    alternatives = ranked_alternatives(sqlite_session, org_b, run_a.id, load_id=1)

    assert alternatives == []
