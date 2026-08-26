"""Supply builder (architecture §2, §6.2): every power unit whose projected
free time falls inside the planning horizon, with its projected free
location and clock state — never filtered on `status = 'AVAILABLE'`
(invariant 6).

Simplification: a power unit's HOS clock is read from `hos_clocks` as-is
(trusted fresh from the ELD, per architecture §4.3) rather than dead-reckoned
forward from `as_of` to `now`. Building the staleness/dead-reckoning
machinery §4.3 describes is a real production concern but out of scope for
this MVP milestone (see docs/DECISIONS.md).

Multi-tenant: every query here is filtered by organization_id, including the
secondary lookups inside _project_free_state — not because a cross-tenant
leak is reachable through a valid power_unit_id (it isn't, since power units
are already org-scoped by the caller), but because the multi-tenancy design
spec's whole premise is that no query is exempt from the filter, as insurance
against a future bug that passes an untrusted id through.
"""
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.assets import Driver, PowerUnit, Trailer
from dispatch.db.models.assignments import Assignment, AssignmentStop
from dispatch.db.models.enums import AssignmentState
from dispatch.db.models.hos import HosClock as HosClockRow
from dispatch.hos.clock import HosClock
from dispatch.hos.types import LatLon
from dispatch.solver.types import DriverProfile, SupplyUnit

_ACTIVE_ASSIGNMENT_STATES = (
    AssignmentState.TENTATIVE,
    AssignmentState.OFFERED,
    AssignmentState.COMMITTED,
    AssignmentState.EN_ROUTE,
)


def _to_domain_clock(row: HosClockRow) -> HosClock:
    return HosClock(
        drive_seconds_remaining=row.drive_seconds_remaining,
        window_seconds_remaining=row.window_seconds_remaining,
        seconds_until_break_required=row.seconds_until_break_required,
        cycle_seconds_remaining=row.cycle_seconds_remaining,
        sleeper_split_state=row.sleeper_split_state,
        current_duty_status=row.current_duty_status,
        as_of=row.as_of,
    )


def build_supply(session: Session, organization_id: int, now: datetime, horizon_end: datetime) -> list[SupplyUnit]:
    power_units = session.scalars(
        select(PowerUnit).where(PowerUnit.organization_id == organization_id)
    ).all()
    hos_by_driver = {
        row.driver_id: row
        for row in session.scalars(
            select(HosClockRow).where(HosClockRow.organization_id == organization_id)
        ).all()
    }
    drivers_by_id = {
        row.id: row
        for row in session.scalars(select(Driver).where(Driver.organization_id == organization_id)).all()
    }
    trailers_by_id = {
        row.id: row
        for row in session.scalars(select(Trailer).where(Trailer.organization_id == organization_id)).all()
    }

    supply_units: list[SupplyUnit] = []
    for pu in power_units:
        trailer = trailers_by_id.get(pu.trailer_id)
        if trailer is None:
            continue  # no trailer attached — not a usable unit of supply right now

        free_at, free_location = _project_free_state(session, pu, now, organization_id)
        if free_at > horizon_end:
            continue

        crew_clocks = []
        crew_drivers = []
        for driver_id in pu.driver_ids:
            hos_row = hos_by_driver.get(driver_id)
            driver_row = drivers_by_id.get(driver_id)
            if hos_row is None or driver_row is None:
                continue
            crew_clocks.append(_to_domain_clock(hos_row))
            crew_drivers.append(
                DriverProfile(
                    driver_id=driver_id,
                    endorsements=list(driver_row.endorsements or []),
                    pay_type=driver_row.pay_type,
                    pay_rate_cents=driver_row.pay_rate_cents,
                    home_time_promised_by=driver_row.home_time_promised_by,
                    current_week_miles=0,  # TODO(Milestone 5+): derive from assignment history
                    target_weekly_miles=driver_row.target_weekly_miles,
                )
            )
        if not crew_clocks:
            continue

        supply_units.append(
            SupplyUnit(
                power_unit_id=pu.id,
                cost_per_mile_cents=_tractor_cost_per_mile(session, pu.tractor_id, organization_id),
                equipment_type=trailer.equipment_type,
                trailer_length_ft=trailer.length_ft,
                trailer_max_weight_lb=trailer.max_weight_lb,
                trailer_temp_min_f=trailer.temp_min_f,
                trailer_temp_max_f=trailer.temp_max_f,
                crew_clocks=crew_clocks,
                crew_drivers=crew_drivers,
                free_at=free_at,
                free_location=free_location,
            )
        )
    return supply_units


def _tractor_cost_per_mile(session: Session, tractor_id: int, organization_id: int) -> int:
    from dispatch.db.models.assets import Tractor

    tractor = session.scalar(
        select(Tractor).where(Tractor.id == tractor_id, Tractor.organization_id == organization_id)
    )
    return tractor.cost_per_mile_cents if tractor is not None else 65


def _project_free_state(
    session: Session, power_unit: PowerUnit, now: datetime, organization_id: int
) -> tuple[datetime, LatLon]:
    """If this unit has an active (not yet completed/cancelled) assignment,
    it's supply as of that trip's last planned stop — otherwise it's supply
    right now, wherever its trailer currently sits."""
    active = session.scalars(
        select(Assignment)
        .where(Assignment.power_unit_id == power_unit.id)
        .where(Assignment.organization_id == organization_id)
        .where(Assignment.state.in_(_ACTIVE_ASSIGNMENT_STATES))
        .order_by(Assignment.created_at.desc())
    ).first()

    if active is not None:
        last_stop = session.scalars(
            select(AssignmentStop)
            .where(AssignmentStop.assignment_id == active.id)
            .where(AssignmentStop.organization_id == organization_id)
            .order_by(AssignmentStop.planned_departure.desc())
        ).first()
        if last_stop is not None:
            from dispatch.db.models.loads import Stop

            stop = session.scalar(
                select(Stop).where(Stop.id == last_stop.stop_id, Stop.organization_id == organization_id)
            )
            return last_stop.planned_departure, LatLon(stop.lat, stop.lon)

    trailer = session.scalar(
        select(Trailer).where(Trailer.id == power_unit.trailer_id, Trailer.organization_id == organization_id)
    )
    if trailer is None:
        # Only reachable via a cross-tenant data inconsistency (a power_unit
        # whose trailer_id points at a trailer in another org) — build_supply
        # shouldn't construct that state, but fail closed with a clear error
        # instead of a bare AttributeError deep in the solver (Finding 5).
        raise ValueError(f"trailer {power_unit.trailer_id} not found for organization {organization_id}")
    location = LatLon(trailer.current_lat, trailer.current_lon) if trailer.current_lat is not None else LatLon(0.0, 0.0)
    return now, location
