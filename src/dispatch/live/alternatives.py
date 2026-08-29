"""Ranked feasible alternatives for the override panel — every other pairing
the solver considered for this load in this run, cheapest first. Not
shadow/report.py's build_disagreement_report, which is a different,
retrospective CSV-override report (see that module's docstring)."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchDecision


def ranked_alternatives(
    session: Session, organization_id: int, run_id: int, load_id: int
) -> list[DispatchDecision]:
    return list(
        session.scalars(
            select(DispatchDecision)
            .where(
                DispatchDecision.organization_id == organization_id,
                DispatchDecision.run_id == run_id,
                DispatchDecision.load_id == load_id,
                DispatchDecision.feasible.is_(True),
                DispatchDecision.chosen.is_(False),
            )
            .order_by(DispatchDecision.cost_cents.asc())
        )
    )
