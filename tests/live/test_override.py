"""dispatch.live.override — a human overriding the agent's live assignment.
Mirrors shadow/overrides.py's org-ownership validation, but raises rather
than silently skipping, since this is a single authenticated write, not a
best-effort batch import (see that module's docstring for the distinction)."""
from datetime import datetime, timezone

import pytest

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import AssignmentState, DispatchRunMode, TriggerReason
from dispatch.live.override import OverrideValidationError, override_assignment

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _seed_run_with_decisions(session, organization_id, load_id=1):
    run = DispatchRun(
        organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=2, n_loads=1,
        solver_ms=1, total_cost_cents=1, mode=DispatchRunMode.AUTO, trigger_reason=TriggerReason.NEW_LOAD,
    )
    session.add(run)
    session.flush()
    chosen = DispatchDecision(organization_id=organization_id, run_id=run.id, load_id=load_id, power_unit_id=1, feasible=True, chosen=True, cost_cents=1000)
    alternative = DispatchDecision(organization_id=organization_id, run_id=run.id, load_id=load_id, power_unit_id=2, feasible=True, chosen=False, cost_cents=1100)
    infeasible = DispatchDecision(organization_id=organization_id, run_id=run.id, load_id=load_id, power_unit_id=3, feasible=False, chosen=False, cost_cents=None)
    session.add_all([chosen, alternative, infeasible])
    session.flush()
    original_assignment = Assignment(
        organization_id=organization_id, load_id=load_id, power_unit_id=1, state=AssignmentState.COMMITTED,
        planned_cost_cents=1000, created_by="SOLVER", created_at=NOW, committed_at=NOW,
    )
    session.add(original_assignment)
    session.commit()
    return run, alternative, infeasible, original_assignment


def test_override_assignment_supersedes_the_original_and_commits_the_alternative(sqlite_session, org_id):
    run, alternative, _, original = _seed_run_with_decisions(sqlite_session, org_id)

    new_assignment = override_assignment(
        sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1,
        decision_id=alternative.id, now=NOW, reason="driver requested this lane",
    )

    assert new_assignment.power_unit_id == 2
    assert new_assignment.state == AssignmentState.COMMITTED
    assert new_assignment.created_by == "DISPATCHER:user-123"
    assert new_assignment.override_reason == "driver requested this lane"
    sqlite_session.refresh(original)
    assert original.state == AssignmentState.SUPERSEDED


def test_override_assignment_supersedes_all_committed_assignments_when_more_than_one_exists(sqlite_session, org_id):
    """Simulates the race the reviewer identified in final-review finding
    C3: two near-simultaneous live-agent runs for the same org both
    committing before either sees the other's Load.status=COVERED write,
    leaving two COMMITTED rows for the same load. override_assignment must
    not crash (a plain .one_or_none() would raise MultipleResultsFound) and
    must supersede every one found."""
    run, alternative, _, original = _seed_run_with_decisions(sqlite_session, org_id)
    duplicate_committed = Assignment(
        organization_id=org_id, load_id=1, power_unit_id=4, state=AssignmentState.COMMITTED,
        planned_cost_cents=1050, created_by="SOLVER", created_at=NOW, committed_at=NOW,
    )
    sqlite_session.add(duplicate_committed)
    sqlite_session.commit()

    new_assignment = override_assignment(
        sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1,
        decision_id=alternative.id, now=NOW,
    )

    assert new_assignment.power_unit_id == 2
    assert new_assignment.state == AssignmentState.COMMITTED
    sqlite_session.refresh(original)
    sqlite_session.refresh(duplicate_committed)
    assert original.state == AssignmentState.SUPERSEDED
    assert duplicate_committed.state == AssignmentState.SUPERSEDED


def test_override_assignment_reason_is_optional(sqlite_session, org_id):
    run, alternative, _, _ = _seed_run_with_decisions(sqlite_session, org_id)

    new_assignment = override_assignment(
        sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1, decision_id=alternative.id, now=NOW,
    )

    assert new_assignment.override_reason is None


def test_override_assignment_rejects_an_infeasible_decision(sqlite_session, org_id):
    run, _, infeasible, _ = _seed_run_with_decisions(sqlite_session, org_id)

    with pytest.raises(OverrideValidationError):
        override_assignment(sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1, decision_id=infeasible.id, now=NOW)


def test_override_assignment_rejects_a_decision_from_another_organization(sqlite_session, make_organization):
    """Calls with org B's organization_id but org A's *real* run_id/load_id/
    decision_id -- a genuine match on run_id and load_id, since those are
    globally-unique autoincrement PKs that would disambiguate the row even
    with the organization_id check deleted entirely. Only the organization_id
    check can cause this to raise; without it, this call would incorrectly
    override org A's assignment under an org B call."""
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run_a, alternative_a, _, original_a = _seed_run_with_decisions(sqlite_session, org_a)

    with pytest.raises(OverrideValidationError):
        override_assignment(sqlite_session, org_b, user_id="user-123", run_id=run_a.id, load_id=1, decision_id=alternative_a.id, now=NOW)

    sqlite_session.refresh(original_a)
    assert original_a.state == AssignmentState.COMMITTED


def test_override_assignment_rejects_a_decision_from_a_different_run_or_load(sqlite_session, org_id):
    run, alternative, _, _ = _seed_run_with_decisions(sqlite_session, org_id, load_id=1)
    other_run, other_alternative, _, _ = _seed_run_with_decisions(sqlite_session, org_id, load_id=2)

    with pytest.raises(OverrideValidationError):
        override_assignment(sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1, decision_id=other_alternative.id, now=NOW)
