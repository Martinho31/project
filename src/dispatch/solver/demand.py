"""Demand builder (architecture §2): loads needing coverage in the horizon —
status NEW with a first-stop pickup window that opens before the horizon ends.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.enums import LoadStatus
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.hos.types import LatLon
from dispatch.solver.types import DemandLoad, StopInfo


def build_demand(
    session: Session, organization_id: int, now: datetime, horizon_end: datetime,
    uncovered_cost_fallback_pct_of_revenue: int = 115,
) -> list[DemandLoad]:
    """`uncovered_cost_fallback_pct_of_revenue` mirrors
    Settings.uncovered_load_cost_fallback_pct_of_revenue — passed explicitly
    rather than imported, so this module's only coupling is to the DB
    session, not to global config."""
    loads = session.scalars(
        select(Load).where(Load.organization_id == organization_id, Load.status == LoadStatus.NEW)
    ).all()
    if not loads:
        return []

    load_ids = [load.id for load in loads]
    requirements_by_load = {
        req.load_id: req
        for req in session.scalars(
            select(LoadRequirement).where(
                LoadRequirement.load_id.in_(load_ids), LoadRequirement.organization_id == organization_id
            )
        )
    }
    stops_by_load: dict[int, list[Stop]] = {}
    for stop in session.scalars(
        select(Stop)
        .where(Stop.load_id.in_(load_ids), Stop.organization_id == organization_id)
        .order_by(Stop.load_id, Stop.sequence)
    ):
        stops_by_load.setdefault(stop.load_id, []).append(stop)

    demand_loads: list[DemandLoad] = []
    for load in loads:
        requirement = requirements_by_load.get(load.id)
        stops = stops_by_load.get(load.id)
        if requirement is None or not stops:
            continue
        if stops[0].window_start > horizon_end:
            continue  # pickup doesn't open until after this cycle's horizon

        demand_loads.append(
            DemandLoad(
                load_id=load.id,
                revenue_cents=load.revenue_cents,
                purchased_transport_cost_cents=(
                    load.purchased_transport_cost_cents
                    if load.purchased_transport_cost_cents is not None
                    else round(load.revenue_cents * uncovered_cost_fallback_pct_of_revenue / 100)
                ),
                equipment_type=requirement.equipment_type,
                min_length_ft=requirement.min_length_ft,
                max_weight_lb=requirement.max_weight_lb,
                required_endorsements=list(requirement.required_endorsements or []),
                team_required=requirement.team_required,
                temp_f=requirement.temp_f,
                stops=[
                    StopInfo(
                        stop_id=s.id,
                        location=LatLon(s.lat, s.lon),
                        appointment_type=s.appointment_type,
                        window_start=s.window_start,
                        window_end=s.window_end,
                        service_time_seconds=s.service_time_minutes * 60,
                        weight_lb=s.weight_lb,
                    )
                    for s in stops
                ],
            )
        )
    return demand_loads
