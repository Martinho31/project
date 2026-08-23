from datetime import datetime, timedelta, timezone

from hypothesis import given, strategies as st

from dispatch.hos.clock import HosClock
from dispatch.hos.simulate import Feasible, simulate_trip
from dispatch.hos.types import AppointmentType, DutyStatus, LatLon, SleeperSplitState, TripStop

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


def _strict_stop(drive_seconds: int, window_start: datetime) -> TripStop:
    return TripStop(
        location=THERE, drive_seconds_from_prev=drive_seconds, miles_from_prev=1,
        appointment_type=AppointmentType.STRICT, window_start=window_start, window_end=window_start,
        service_time_seconds=0,
    )


@given(
    drive_seconds=st.integers(min_value=0, max_value=5 * 3600),
    window_start_offset=st.integers(min_value=0, max_value=20 * 3600),
    extra_slack=st.integers(min_value=0, max_value=20 * 3600),
)
def test_widening_a_strict_appointment_window_never_turns_feasible_into_infeasible(
    drive_seconds, window_start_offset, extra_slack
):
    driver = fresh_clock()
    narrower = START + timedelta(seconds=window_start_offset)
    wider = narrower + timedelta(seconds=extra_slack)

    result_narrow = simulate_trip([driver], HERE, START, [_strict_stop(drive_seconds, narrower)])
    result_wide = simulate_trip([driver], HERE, START, [_strict_stop(drive_seconds, wider)])

    if isinstance(result_narrow, Feasible):
        assert isinstance(result_wide, Feasible)


@given(drive_seconds=st.integers(min_value=0, max_value=20 * 3600))
def test_simulate_trip_is_deterministic_for_identical_inputs(drive_seconds):
    driver = fresh_clock()
    stops = [_strict_stop(drive_seconds, START + timedelta(hours=40))]

    result_a = simulate_trip([driver], HERE, START, stops)
    result_b = simulate_trip([driver], HERE, START, stops)

    assert result_a == result_b
