"""The leg-by-leg rollforward simulation. See docs/hos-design-notes.md.

`split_drive_into_segments` is the automatic rest-inserter: it never elects a
sleeper-berth split (that's a driver/dispatcher choice reflected in the ELD
data, not something a planner invents) — only 30-minute breaks, 10-hour
resets, and 34-hour restarts. For a crew of 2, it prefers switching the active
driver over stopping the truck whenever the co-driver has capacity.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from dispatch.hos.clock import HosClock
from dispatch.hos.types import AppointmentType, DutyStatus, InfeasibilityReason, LatLon, TripLegEvent, TripStop


@dataclass(frozen=True, slots=True)
class Segment:
    kind: str  # "DRIVE" | "BREAK_30MIN" | "RESET_10HR" | "RESTART_34HR"
    duration_seconds: int
    driver_index: int


def _drivable_now(c: HosClock, remaining: int) -> int:
    return min(
        remaining,
        c.drive_seconds_remaining,
        c.window_seconds_remaining,
        c.seconds_until_break_required,
        c.cycle_seconds_remaining,
    )


def split_drive_into_segments(
    crew: list[HosClock], active_idx: int, drive_seconds: int
) -> tuple[list[Segment], list[HosClock], int]:
    segments: list[Segment] = []
    working = list(crew)
    active = active_idx
    remaining = drive_seconds

    while remaining > 0:
        drivable = _drivable_now(working[active], remaining)

        if drivable <= 0:
            switched = False
            for i, candidate in enumerate(working):
                if i == active:
                    continue
                if _drivable_now(candidate, remaining) > 0:
                    active = i
                    switched = True
                    break
            if switched:
                continue

            blocked = working[active]
            if blocked.cycle_seconds_remaining <= 0:
                kind, duration = "RESTART_34HR", HosClock.RESTART_SECONDS
            elif blocked.drive_seconds_remaining <= 0 or blocked.window_seconds_remaining <= 0:
                kind, duration = "RESET_10HR", HosClock.RESET_SECONDS
            else:
                kind, duration = "BREAK_30MIN", 1800
            segments.append(Segment(kind, duration, driver_index=active))
            working = [c.advance(duration, DutyStatus.OFF) for c in working]
            continue

        segments.append(Segment("DRIVE", drivable, driver_index=active))
        working = [
            c.advance(drivable, DutyStatus.D) if i == active else c.advance(drivable, DutyStatus.SB)
            for i, c in enumerate(working)
        ]
        remaining -= drivable

    return segments, working, active


@dataclass(frozen=True, slots=True)
class Feasible:
    arrival_times: list[datetime]
    departure_times: list[datetime]
    end_location: LatLon
    end_time: datetime
    end_clocks: list[HosClock]
    events: list[TripLegEvent]
    used_adverse_conditions: bool = False


@dataclass(frozen=True, slots=True)
class Infeasible:
    reason: InfeasibilityReason
    detail: str
    at_stop_index: int | None = None


def simulate_trip(
    crew: list[HosClock],
    start_location: LatLon,
    start_time: datetime,
    stops: list[TripStop],
    adverse_conditions: bool = False,
) -> Feasible | Infeasible:
    """Roll the crew's duty clock(s) forward through every stop, inserting
    mandatory rest where the regulation requires it. Returns FEASIBLE with
    the full factual ledger, or INFEASIBLE with the reason — never a filter,
    always a simulation (architecture invariant 1)."""
    if adverse_conditions:
        # +2h drive/window, for THIS call only — never persisted to the
        # driver's real clock. Audited via the used_adverse_conditions flag.
        working_crew = [
            replace(
                c,
                drive_seconds_remaining=c.drive_seconds_remaining + 2 * 3600,
                window_seconds_remaining=c.window_seconds_remaining + 2 * 3600,
            )
            for c in crew
        ]
    else:
        working_crew = list(crew)

    active = 0
    cursor = start_time
    events: list[TripLegEvent] = []
    arrival_times: list[datetime] = []
    departure_times: list[datetime] = []

    for idx, stop in enumerate(stops):
        segments, working_crew, active = split_drive_into_segments(
            working_crew, active, stop.drive_seconds_from_prev
        )
        for seg in segments:
            seg_start = cursor
            cursor = cursor + timedelta(seconds=seg.duration_seconds)
            events.append(
                TripLegEvent(
                    kind=seg.kind,
                    driver_index=seg.driver_index,
                    start_time=seg_start,
                    end_time=cursor,
                    miles=stop.miles_from_prev if seg.kind == "DRIVE" else None,
                )
            )

        arrival = cursor
        arrival_times.append(arrival)

        if stop.appointment_type == AppointmentType.STRICT and arrival > stop.window_start:
            return Infeasible(
                reason=InfeasibilityReason.MISSED_APPOINTMENT,
                detail=f"would arrive {arrival.isoformat()} but strict appointment is {stop.window_start.isoformat()}",
                at_stop_index=idx,
            )

        if arrival < stop.window_start:
            wait_seconds = int((stop.window_start - arrival).total_seconds())
            wait_start = cursor
            working_crew = [c.advance(wait_seconds, DutyStatus.ON) for c in working_crew]
            cursor = cursor + timedelta(seconds=wait_seconds)
            events.append(TripLegEvent(kind="WAIT", driver_index=None, start_time=wait_start, end_time=cursor))

        service_start = cursor
        working_crew = [c.advance(stop.service_time_seconds, DutyStatus.ON) for c in working_crew]
        cursor = cursor + timedelta(seconds=stop.service_time_seconds)
        events.append(TripLegEvent(kind="SERVICE", driver_index=None, start_time=service_start, end_time=cursor))
        departure_times.append(cursor)

    return Feasible(
        arrival_times=arrival_times,
        departure_times=departure_times,
        end_location=stops[-1].location if stops else start_location,
        end_time=cursor,
        end_clocks=working_crew,
        events=events,
        used_adverse_conditions=adverse_conditions,
    )
