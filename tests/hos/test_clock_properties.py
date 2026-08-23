"""Property tests for HosClock (Milestone 1 gate requirement)."""
from datetime import datetime, timezone

from hypothesis import given, strategies as st

from dispatch.hos.clock import HosClock
from dispatch.hos.types import DutyStatus, SleeperSplitState

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


@st.composite
def clocks(draw):
    drive = draw(st.integers(min_value=0, max_value=HosClock.DRIVE_LIMIT_SECONDS))
    window = draw(st.integers(min_value=0, max_value=HosClock.WINDOW_LIMIT_SECONDS))
    break_req = draw(st.integers(min_value=0, max_value=HosClock.BREAK_THRESHOLD_SECONDS))
    cycle = draw(st.integers(min_value=0, max_value=70 * 3600))
    return HosClock(
        drive_seconds_remaining=drive,
        window_seconds_remaining=window,
        seconds_until_break_required=break_req,
        cycle_seconds_remaining=cycle,
        sleeper_split_state=SleeperSplitState.NONE,
        current_duty_status=DutyStatus.OFF,
        as_of=NOW,
    )


@given(clock=clocks(), drive_seconds=st.integers(min_value=0))
def test_consuming_drive_time_never_increases_any_remaining_clock(clock, drive_seconds):
    duration = min(
        drive_seconds,
        clock.drive_seconds_remaining,
        clock.window_seconds_remaining,
        clock.seconds_until_break_required,
        clock.cycle_seconds_remaining,
    )
    result = clock.advance(duration, DutyStatus.D)

    assert result.drive_seconds_remaining <= clock.drive_seconds_remaining
    assert result.window_seconds_remaining <= clock.window_seconds_remaining
    assert result.seconds_until_break_required <= clock.seconds_until_break_required
    assert result.cycle_seconds_remaining <= clock.cycle_seconds_remaining


@given(clock=clocks(), duration=st.integers(min_value=0, max_value=40 * 3600), status=st.sampled_from(list(DutyStatus)))
def test_advance_is_deterministic(clock, duration, status):
    if status == DutyStatus.D:
        duration = min(
            duration, clock.drive_seconds_remaining, clock.window_seconds_remaining,
            clock.seconds_until_break_required, clock.cycle_seconds_remaining,
        )
    result_a = clock.advance(duration, status)
    result_b = clock.advance(duration, status)
    assert result_a == result_b
