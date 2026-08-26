"""Daily disagreement report (Milestone 5 gate): for every logged dispatcher
override, compare the solver's chosen pairing against the human's actual
pick, with the dollar delta and the solver's stated reason for the
disagreement. This is the highest-value output of shadow mode (architecture
§12) — most early disagreements are expected to be missing constraints, not
genuine solver wins.
"""
from dataclasses import dataclass

from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchDecision
from dispatch.db.models.assignments import Assignment  # noqa: F401 — kept for future joins


@dataclass(frozen=True)
class DisagreementRow:
    load_id: int
    solver_unit_id: int | None
    human_unit_id: int | None
    solver_cost_cents: int | None
    human_cost_cents: int | None  # None if the solver never evaluated this pairing as feasible
    dollar_delta_cents: int | None  # human - solver; None if human_cost is unknown
    solver_reason: str
    reason_code: str | None
    notes: str | None


def _decision(session: Session, organization_id: int, run_id: int, load_id: int, power_unit_id: int) -> DispatchDecision | None:
    return (
        session.query(DispatchDecision)
        .filter_by(organization_id=organization_id, run_id=run_id, load_id=load_id, power_unit_id=power_unit_id)
        .first()
    )


def build_disagreement_report(session: Session, organization_id: int, run_id: int) -> list[DisagreementRow]:
    from dispatch.db.models.audit import DispatcherOverride

    rows: list[DisagreementRow] = []
    overrides = session.query(DispatcherOverride).filter_by(organization_id=organization_id, run_id=run_id).all()

    for o in overrides:
        solver_decision = (
            session.query(DispatchDecision)
            .filter_by(organization_id=organization_id, run_id=run_id, load_id=o.load_id, chosen=True)
            .first()
        )
        human_decision = (
            _decision(session, organization_id, run_id, o.load_id, o.human_unit_id) if o.human_unit_id is not None else None
        )

        solver_cost = solver_decision.cost_cents if solver_decision else None
        human_cost = human_decision.cost_cents if (human_decision and human_decision.feasible) else None
        delta = (human_cost - solver_cost) if (human_cost is not None and solver_cost is not None) else None

        if o.human_unit_id is None:
            solver_reason = "dispatcher left the load uncovered"
        elif human_decision is None:
            solver_reason = "solver never evaluated the human's chosen unit for this load this run"
        elif not human_decision.feasible:
            solver_reason = f"human's choice was infeasible per the solver: {human_decision.infeasibility_reason.value}"
        elif delta is not None and delta > 0:
            solver_reason = "feasible alternative; solver's pick was cheaper"
        elif delta is not None and delta < 0:
            solver_reason = "feasible alternative; human's pick was actually cheaper (likely a missing cost-model constraint)"
        else:
            solver_reason = "feasible alternative; equal cost"

        rows.append(
            DisagreementRow(
                load_id=o.load_id,
                solver_unit_id=o.solver_unit_id,
                human_unit_id=o.human_unit_id,
                solver_cost_cents=solver_cost,
                human_cost_cents=human_cost,
                dollar_delta_cents=delta,
                solver_reason=solver_reason,
                reason_code=o.reason_code,
                notes=o.notes,
            )
        )
    return rows
