"""Integration tests for simulate_trip — the full leg-by-leg rollforward.
Unlike test_clock.py and test_leg_splitter.py (which test the primitives in
isolation), these exercise the whole loop: driving, rest insertion,
appointment checks, and waiting.
"""
from datetime import datetime, timedelta, timezone

from dispatch.hos.clock import HosClock
from dispatch.hos.simulate import Feasible, Infeasible, simulate_trip
from dispatch.hos.types import AppointmentType, DutyStatus, InfeasibilityReason, LatLon, SleeperSplitState, TripStop

START = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
HERE = LatLon(44.98, -93.27)
THERE = LatLon(41.88, -87.63)


def fresh_clock(**overrides) -> HosClock:
    base = dict(
        drive_seconds_remaining=11 * 3600,
        window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600,
        cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE,
        current_duty_status=DutyStatus.OFF,
        as_of=START,
    )
    base.update(overrides)
    return HosClock(**base)


def test_the_canonical_case_five_miles_out_with_forty_minutes_left_is_infeasible():
    """The single most important test in the repo: a truck that LOOKS
    available (5 miles from the shipper) is infeasible for a 400-mile run
    once you actually roll the clock forward, because the mandatory 10-hour
    reset triggered by having only 40 minutes of drive left blows through the
    strict delivery appointment. Distance-based dispatch cannot see this."""
    driver = fresh_clock(drive_seconds_remaining=40 * 60)
    stops = [
        TripStop(
            location=HERE, drive_seconds_from_prev=5 * 60, miles_from_prev=5,
            appointment_type=AppointmentType.FCFS,
            window_start=START, window_end=START + timedelta(hours=8),
            service_time_seconds=30 * 60,
        ),
        TripStop(
            location=THERE, drive_seconds_from_prev=7 * 3600 + 20 * 60, miles_from_prev=400,
            appointment_type=AppointmentType.STRICT,
            window_start=START + timedelta(hours=9), window_end=START + timedelta(hours=9),
            service_time_seconds=60 * 60,
        ),
    ]

    result = simulate_trip([driver], HERE, START, stops)

    assert isinstance(result, Infeasible)
    assert result.reason == InfeasibilityReason.MISSED_APPOINTMENT
    assert result.at_stop_index == 1


def test_strict_appointment_missed_by_five_minutes_is_infeasible_not_expensive():
    driver = fresh_clock()
    stops = [
        TripStop(
            location=THERE, drive_seconds_from_prev=2 * 3600, miles_from_prev=120,
            appointment_type=AppointmentType.STRICT,
            window_start=START + timedelta(hours=2) - timedelta(minutes=5),
            window_end=START + timedelta(hours=2) - timedelta(minutes=5),
            service_time_seconds=30 * 60,
        ),
    ]

    result = simulate_trip([driver], HERE, START, stops)

    assert isinstance(result, Infeasible)
    assert result.reason == InfeasibilityReason.MISSED_APPOINTMENT
    assert result.at_stop_index == 0


def test_early_arrival_inserts_a_wait_and_the_wait_is_charged_to_the_window():
    """Required case: arriving before the window opens inserts a wait, and
    that wait — being on-duty-not-driving — burns the 14-hour window."""
    driver = fresh_clock()
    drive_seconds = 3600
    stops = [
        TripStop(
            location=THERE, drive_seconds_from_prev=drive_seconds, miles_from_prev=60,
            appointment_type=AppointmentType.WINDOW,
            window_start=START + timedelta(hours=3), window_end=START + timedelta(hours=5),
            service_time_seconds=30 * 60,
        ),
    ]

    result = simulate_trip([driver], HERE, START, stops)

    assert isinstance(result, Feasible)
    wait_events = [e for e in result.events if e.kind == "WAIT"]
    assert len(wait_events) == 1
    expected_wait_seconds = 3 * 3600 - drive_seconds
    assert (wait_events[0].end_time - wait_events[0].start_time).total_seconds() == expected_wait_seconds
    # window burned by: drive + wait + service, exactly — nothing recovered by waiting
    total_window_burned = drive_seconds + expected_wait_seconds + 30 * 60
    assert result.end_clocks[0].window_seconds_remaining == 14 * 3600 - total_window_burned
    assert result.departure_times[0] == START + timedelta(hours=3, minutes=30)


def test_team_run_that_neither_driver_could_complete_solo_is_feasible():
    """Required case, exercised end-to-end: a long single leg that exceeds
    either driver's remaining hours alone is feasible for the team via a
    driver switch, with no rest segment inserted."""
    driver_a = fresh_clock(drive_seconds_remaining=3 * 3600)
    driver_b = fresh_clock(drive_seconds_remaining=3 * 3600)
    stops = [
        TripStop(
            location=THERE, drive_seconds_from_prev=5 * 3600, miles_from_prev=300,
            appointment_type=AppointmentType.FCFS,
            window_start=START, window_end=START + timedelta(hours=12),
            service_time_seconds=30 * 60,
        ),
    ]

    result = simulate_trip([driver_a, driver_b], HERE, START, stops)

    assert isinstance(result, Feasible)
    assert not any(e.kind in ("BREAK_30MIN", "RESET_10HR", "RESTART_34HR") for e in result.events)
    assert len(result.end_clocks) == 2


def test_adverse_conditions_extends_drive_and_window_only_when_explicitly_flagged():
    """A leg that needs 11.5h of driving against a 10h remaining budget must
    take a full 10-hour reset normally; with adverse_conditions=True (+2h),
    the same driver covers it without one. The flag must never mutate the
    caller's real clock object."""
    driver = fresh_clock(drive_seconds_remaining=10 * 3600, seconds_until_break_required=8 * 3600)
    stops = [
        TripStop(
            location=THERE, drive_seconds_from_prev=11 * 3600 + 30 * 60, miles_from_prev=700,
            appointment_type=AppointmentType.FCFS,
            window_start=START, window_end=START + timedelta(hours=30),
            service_time_seconds=0,
        ),
    ]

    without_flag = simulate_trip([driver], HERE, START, stops)
    with_flag = simulate_trip([driver], HERE, START, stops, adverse_conditions=True)

    assert isinstance(without_flag, Feasible)
    assert any(e.kind == "RESET_10HR" for e in without_flag.events)
    assert without_flag.used_adverse_conditions is False

    assert isinstance(with_flag, Feasible)
    assert not any(e.kind == "RESET_10HR" for e in with_flag.events)
    assert with_flag.used_adverse_conditions is True

    # driver's real clock object was never mutated by the flag
    assert driver.drive_seconds_remaining == 10 * 3600
