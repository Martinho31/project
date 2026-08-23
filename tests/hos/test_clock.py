"""Golden suite for HosClock.advance() — the single state-transition primitive
every HOS rule reduces to. See docs/hos-design-notes.md (written during the
Milestone 1 design review) for the rule table this encodes.
"""
from datetime import datetime, timezone

import pytest

from dispatch.hos.clock import HosClock
from dispatch.hos.types import DutyStatus, SleeperSplitState

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def fresh_clock(**overrides) -> HosClock:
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


def test_driving_consumes_all_four_clocks_equally():
    clock = fresh_clock()
    result = clock.advance(3600, DutyStatus.D)

    assert result.drive_seconds_remaining == 10 * 3600
    assert result.window_seconds_remaining == 13 * 3600
    assert result.seconds_until_break_required == 7 * 3600
    assert result.cycle_seconds_remaining == 69 * 3600


def test_on_duty_not_driving_burns_window_and_cycle_but_not_drive_time():
    """Architecture §4.2's required case: waiting at a shipper on-duty-not-
    driving still burns the 14-hour window, even though the driver never
    turned a wheel."""
    clock = fresh_clock(seconds_until_break_required=1000)  # short, so we can see it's untouched
    result = clock.advance(600, DutyStatus.ON)  # 10 min, below the 30-min break threshold

    assert result.drive_seconds_remaining == 11 * 3600  # untouched
    assert result.window_seconds_remaining == 14 * 3600 - 600
    assert result.cycle_seconds_remaining == 70 * 3600 - 600
    assert result.seconds_until_break_required == 1000  # untouched — short ON doesn't satisfy or consume the break


def test_on_duty_not_driving_at_least_30_min_satisfies_the_break_requirement():
    """2020 rule change: the 30-minute break can be satisfied by on-duty-
    not-driving time, not only off-duty."""
    clock = fresh_clock(seconds_until_break_required=100)
    result = clock.advance(1800, DutyStatus.ON)

    assert result.seconds_until_break_required == 8 * 3600
    assert result.window_seconds_remaining == 14 * 3600 - 1800


def test_a_three_hour_off_duty_break_does_not_extend_the_14_hour_window():
    """Required case: the 14-hour window is not extendable by off-duty
    breaks short of a full qualifying reset — it just keeps ticking down."""
    clock = fresh_clock(
        drive_seconds_remaining=5 * 3600,
        window_seconds_remaining=6 * 3600,
    )
    result = clock.advance(3 * 3600, DutyStatus.OFF)

    assert result.window_seconds_remaining == 3 * 3600  # burned, not preserved
    assert result.drive_seconds_remaining == 5 * 3600  # drive clock untouched by off-duty


def test_off_duty_under_thirty_minutes_does_not_satisfy_the_break_requirement():
    clock = fresh_clock(seconds_until_break_required=100)
    result = clock.advance(600, DutyStatus.OFF)

    assert result.seconds_until_break_required == 100  # unchanged, too short to count


def test_off_duty_between_thirty_minutes_and_ten_hours_satisfies_break_but_not_full_reset():
    clock = fresh_clock(
        drive_seconds_remaining=2 * 3600,
        window_seconds_remaining=1 * 3600,
        seconds_until_break_required=100,
    )
    result = clock.advance(5 * 3600, DutyStatus.OFF)

    assert result.seconds_until_break_required == 8 * 3600  # satisfied
    assert result.drive_seconds_remaining == 2 * 3600  # not a full reset
    assert result.window_seconds_remaining == 1 * 3600 - 5 * 3600  # still just burning down


def test_off_duty_ten_consecutive_hours_fully_resets_drive_window_and_break_but_not_cycle():
    clock = fresh_clock(
        drive_seconds_remaining=0,
        window_seconds_remaining=0,
        seconds_until_break_required=0,
        cycle_seconds_remaining=20 * 3600,
    )
    result = clock.advance(10 * 3600, DutyStatus.OFF)

    assert result.drive_seconds_remaining == 11 * 3600
    assert result.window_seconds_remaining == 14 * 3600
    assert result.seconds_until_break_required == 8 * 3600
    assert result.cycle_seconds_remaining == 20 * 3600  # untouched — only a 34h restart clears the cycle


def test_off_duty_thirty_four_consecutive_hours_also_resets_the_cycle():
    """Required case: 34-hour restart resets the cycle."""
    clock = fresh_clock(
        drive_seconds_remaining=0,
        window_seconds_remaining=0,
        seconds_until_break_required=0,
        cycle_seconds_remaining=5 * 3600,
    )
    result = clock.advance(34 * 3600, DutyStatus.OFF)

    assert result.drive_seconds_remaining == 11 * 3600
    assert result.window_seconds_remaining == 14 * 3600
    assert result.seconds_until_break_required == 8 * 3600
    assert result.cycle_seconds_remaining == 70 * 3600


def test_sleeper_berth_status_follows_the_same_rest_rules_as_off_duty():
    clock = fresh_clock(drive_seconds_remaining=0, window_seconds_remaining=0, seconds_until_break_required=0)
    result = clock.advance(10 * 3600, DutyStatus.SB)

    assert result.drive_seconds_remaining == 11 * 3600
    assert result.window_seconds_remaining == 14 * 3600


def test_eight_two_sleeper_split_resets_drive_and_window_like_a_full_reset():
    """Required case: neither the 8h nor the 2h period alone counts against
    the 14, but the completed pair restores drive/window exactly as a
    qualifying 10-consecutive-hour break would — computed correctly once the
    short period completes."""
    clock = fresh_clock(
        drive_seconds_remaining=1 * 3600,
        window_seconds_remaining=2 * 3600,
        seconds_until_break_required=0,
        cycle_seconds_remaining=30 * 3600,
    )
    result = clock.apply_sleeper_split_pair(8, 2)

    assert result.drive_seconds_remaining == 11 * 3600
    assert result.window_seconds_remaining == 14 * 3600
    assert result.seconds_until_break_required == 8 * 3600
    assert result.cycle_seconds_remaining == 30 * 3600  # untouched, same as a plain 10h reset


def test_seven_three_sleeper_split_resets_drive_and_window_like_a_full_reset():
    """Required case: the different (7/3) pairing behaves the same way."""
    clock = fresh_clock(
        drive_seconds_remaining=1 * 3600,
        window_seconds_remaining=2 * 3600,
        seconds_until_break_required=0,
    )
    result = clock.apply_sleeper_split_pair(7, 3)

    assert result.drive_seconds_remaining == 11 * 3600
    assert result.window_seconds_remaining == 14 * 3600
    assert result.seconds_until_break_required == 8 * 3600


def test_sleeper_split_accepts_either_chronological_order():
    """The short period can be taken before the long one — only the pair of
    hour-values matters, not which came first."""
    clock = fresh_clock(drive_seconds_remaining=1 * 3600, window_seconds_remaining=2 * 3600)
    result = clock.apply_sleeper_split_pair(2, 8)

    assert result.drive_seconds_remaining == 11 * 3600
    assert result.window_seconds_remaining == 14 * 3600


def test_sleeper_split_rejects_any_pairing_other_than_eight_two_or_seven_three():
    clock = fresh_clock()
    with pytest.raises(ValueError):
        clock.apply_sleeper_split_pair(6, 4)
