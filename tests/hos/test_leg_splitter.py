"""TDD for the automatic rest-insertion algorithm: given a crew and a drive
duration, decide where 30-minute breaks / 10-hour resets / 34-hour restarts
must be inserted, and — for a team — when to switch the active driver instead
of stopping the truck.
"""
from datetime import datetime, timezone

from dispatch.hos.clock import HosClock
from dispatch.hos.simulate import split_drive_into_segments
from dispatch.hos.types import DutyStatus, SleeperSplitState

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def clock(**overrides) -> HosClock:
    base = dict(
        drive_seconds_remaining=11 * 3600,
        window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600,
        cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE,
        current_duty_status=DutyStatus.OFF,
        as_of=NOW,
    )
    base.update(overrides)
    return HosClock(**base)


def test_a_short_drive_within_all_limits_is_a_single_segment():
    segments, crew, active = split_drive_into_segments([clock()], active_idx=0, drive_seconds=3600)

    assert [s.kind for s in segments] == ["DRIVE"]
    assert segments[0].duration_seconds == 3600
    assert crew[0].drive_seconds_remaining == 10 * 3600
    assert active == 0


def test_thirty_minute_break_inserted_at_eight_cumulative_driving_hours_and_trip_replanned():
    """Required case: a 9-hour drive request with only 8h until a break is
    due must produce DRIVE(8h), BREAK(30min), DRIVE(1h) — the remainder is
    still delivered, just replanned around the mandatory break."""
    c = clock(seconds_until_break_required=8 * 3600)
    segments, crew, active = split_drive_into_segments([c], active_idx=0, drive_seconds=9 * 3600)

    assert [s.kind for s in segments] == ["DRIVE", "BREAK_30MIN", "DRIVE"]
    assert segments[0].duration_seconds == 8 * 3600
    assert segments[1].duration_seconds == 1800
    assert segments[2].duration_seconds == 1 * 3600
    assert crew[0].seconds_until_break_required == 7 * 3600  # 8h reset by the break, then 1h more driven
    assert crew[0].drive_seconds_remaining == 11 * 3600 - 9 * 3600


def test_ten_hour_reset_inserted_when_drive_or_window_limit_binds():
    c = clock(drive_seconds_remaining=2 * 3600, seconds_until_break_required=8 * 3600)
    segments, crew, active = split_drive_into_segments([c], active_idx=0, drive_seconds=4 * 3600)

    assert [s.kind for s in segments] == ["DRIVE", "RESET_10HR", "DRIVE"]
    assert segments[0].duration_seconds == 2 * 3600
    assert segments[1].duration_seconds == 10 * 3600
    assert segments[2].duration_seconds == 2 * 3600
    assert crew[0].drive_seconds_remaining == 11 * 3600 - 2 * 3600


def test_thirty_four_hour_restart_inserted_when_cycle_is_exhausted():
    c = clock(cycle_seconds_remaining=1 * 3600, drive_seconds_remaining=5 * 3600, seconds_until_break_required=8 * 3600)
    segments, crew, active = split_drive_into_segments([c], active_idx=0, drive_seconds=3 * 3600)

    assert [s.kind for s in segments] == ["DRIVE", "RESTART_34HR", "DRIVE"]
    assert segments[1].duration_seconds == 34 * 3600
    assert crew[0].cycle_seconds_remaining == 70 * 3600 - 2 * 3600  # drove 2h more after the restart


def test_team_switches_active_driver_instead_of_stopping_the_truck():
    """Required case: the second driver's independent clock enables a run
    neither could do solo. Driver A has 2h left, driver B has 3h left —
    neither alone covers the requested 5h leg, but relaying does, with no
    rest segment inserted at all."""
    driver_a = clock(drive_seconds_remaining=2 * 3600)
    driver_b = clock(drive_seconds_remaining=3 * 3600)

    segments, crew, active = split_drive_into_segments([driver_a, driver_b], active_idx=0, drive_seconds=5 * 3600)

    assert [s.kind for s in segments] == ["DRIVE", "DRIVE"]  # no BREAK/RESET/RESTART — just a driver switch
    assert active == 1
    assert segments[0].driver_index == 0
    assert segments[0].duration_seconds == 2 * 3600
    assert segments[1].driver_index == 1
    assert segments[1].duration_seconds == 3 * 3600
    # both drivers' clocks are now exactly exhausted — the 5h only got
    # covered because it was split across two independent budgets
    assert crew[0].drive_seconds_remaining == 0
    assert crew[0].current_duty_status == DutyStatus.SB
    assert crew[1].drive_seconds_remaining == 0
