"""Unit test per cost term (Milestone 3 gate), plus the breakdown-sums-to-
total and explain_cost tests."""
from datetime import datetime, timedelta, timezone

from dispatch.cost.config import CostWeights
from dispatch.cost.model import (
    deadhead_cost_cents,
    driver_pay_cents,
    expected_detention_cost_cents,
    fairness_penalty_cents,
    home_time_penalty_cents,
    repositioning_value_cents,
    rest_cost_cents,
    service_failure_cost_cents,
)
from dispatch.cost.types import DriverPayType
from dispatch.hos.types import TripLegEvent

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def event(kind: str) -> TripLegEvent:
    return TripLegEvent(kind=kind, driver_index=0, start_time=NOW, end_time=NOW)

WEIGHTS = CostWeights()


def test_deadhead_cost_is_miles_times_tractor_cost_per_mile():
    assert deadhead_cost_cents(deadhead_miles=120, cost_per_mile_cents=65) == 120 * 65


def test_deadhead_cost_rounds_to_the_nearest_cent():
    assert deadhead_cost_cents(deadhead_miles=10.3, cost_per_mile_cents=65) == round(10.3 * 65)


def test_per_mile_driver_pay_is_rate_times_total_trip_miles():
    """architecture §5: driver_pay(deadhead + loaded miles, hours)."""
    pay = driver_pay_cents(
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60,
        total_trip_miles=450, drive_seconds=0, revenue_cents=0,
    )
    assert pay == 450 * 60


def test_hourly_driver_pay_is_rate_times_this_drivers_own_drive_hours():
    pay = driver_pay_cents(
        pay_type=DriverPayType.HOURLY, pay_rate_cents=2500,
        total_trip_miles=0, drive_seconds=5 * 3600 + 1800, revenue_cents=0,
    )
    assert pay == round(2500 * 5.5)


def test_percentage_driver_pay_is_basis_points_of_revenue():
    """pay_rate_cents for PERCENTAGE holds basis points, not cents — 2800
    means 28.00% of revenue."""
    pay = driver_pay_cents(
        pay_type=DriverPayType.PERCENTAGE, pay_rate_cents=2800,
        total_trip_miles=0, drive_seconds=0, revenue_cents=100_000,
    )
    assert pay == round(100_000 * 2800 / 10_000)


def test_detention_charges_only_dwell_time_beyond_free_time():
    cost = expected_detention_cost_cents(dwell_p50_minutes=180, weights=WEIGHTS)
    billable_minutes = 180 - WEIGHTS.free_time_minutes
    assert cost == billable_minutes * WEIGHTS.detention_cents_per_minute


def test_detention_within_free_time_is_zero():
    cost = expected_detention_cost_cents(dwell_p50_minutes=90, weights=WEIGHTS)  # < 120 free_time_minutes
    assert cost == 0


def test_detention_falls_back_to_default_assumed_dwell_when_no_facility_data_yet():
    cost = expected_detention_cost_cents(dwell_p50_minutes=None, weights=WEIGHTS)
    billable_minutes = max(0, WEIGHTS.default_assumed_dwell_minutes - WEIGHTS.free_time_minutes)
    assert cost == billable_minutes * WEIGHTS.detention_cents_per_minute


def test_service_failure_cost_is_the_flat_penalty_when_window_will_be_missed():
    assert service_failure_cost_cents(will_miss_preferred_window=True, weights=WEIGHTS) == WEIGHTS.service_failure_penalty_cents


def test_service_failure_cost_is_zero_when_window_will_be_met():
    assert service_failure_cost_cents(will_miss_preferred_window=False, weights=WEIGHTS) == 0


def test_rest_cost_prices_a_ten_hour_reset():
    events = [event("DRIVE"), event("RESET_10HR"), event("DRIVE")]
    assert rest_cost_cents(events, WEIGHTS) == WEIGHTS.reset_10hr_cost_cents


def test_rest_cost_prices_a_thirty_four_hour_restart_higher():
    events = [event("DRIVE"), event("RESTART_34HR")]
    assert rest_cost_cents(events, WEIGHTS) == WEIGHTS.restart_34hr_cost_cents
    assert WEIGHTS.restart_34hr_cost_cents > WEIGHTS.reset_10hr_cost_cents


def test_rest_cost_is_zero_for_a_thirty_minute_break():
    """A mandated 30-minute break isn't priced as a separate line — it's
    already reflected in driver pay (hourly) or has no marginal cost
    (per-mile)."""
    events = [event("DRIVE"), event("BREAK_30MIN"), event("DRIVE")]
    assert rest_cost_cents(events, WEIGHTS) == 0


def test_rest_cost_sums_multiple_rest_events_in_one_trip():
    events = [event("RESET_10HR"), event("DRIVE"), event("RESET_10HR")]
    assert rest_cost_cents(events, WEIGHTS) == 2 * WEIGHTS.reset_10hr_cost_cents


def test_repositioning_into_a_hot_market_is_a_credit_that_reduces_cost():
    """architecture §5: the term is SUBTRACTED — ending up somewhere
    desirable should reduce total cost."""
    cost_contribution = repositioning_value_cents(value_index=130, weights=WEIGHTS)  # 30 pts above neutral
    assert cost_contribution == -30 * WEIGHTS.repositioning_cents_per_index_point
    assert cost_contribution < 0


def test_repositioning_into_a_cold_market_is_a_penalty_that_increases_cost():
    cost_contribution = repositioning_value_cents(value_index=70, weights=WEIGHTS)  # 30 pts below neutral
    assert cost_contribution == 30 * WEIGHTS.repositioning_cents_per_index_point
    assert cost_contribution > 0


def test_repositioning_at_the_neutral_index_is_zero():
    assert repositioning_value_cents(value_index=100, weights=WEIGHTS) == 0


def test_repositioning_with_no_market_data_is_treated_as_neutral_not_penalized():
    assert repositioning_value_cents(value_index=None, weights=WEIGHTS) == 0


def test_home_time_penalty_is_zero_when_arriving_on_or_before_the_promise():
    promised = NOW + timedelta(hours=10)
    assert home_time_penalty_cents(promised, trip_end_time=NOW, hard_cutoff_hours=24, weights=WEIGHTS) == 0
    assert home_time_penalty_cents(promised, trip_end_time=promised, hard_cutoff_hours=24, weights=WEIGHTS) == 0


def test_home_time_penalty_escalates_with_hours_late():
    promised = NOW
    penalty_at_2h = home_time_penalty_cents(promised, NOW + timedelta(hours=2), hard_cutoff_hours=24, weights=WEIGHTS)
    penalty_at_10h = home_time_penalty_cents(promised, NOW + timedelta(hours=10), hard_cutoff_hours=24, weights=WEIGHTS)
    assert 0 < penalty_at_2h < penalty_at_10h


def test_home_time_penalty_is_prohibitive_at_the_hard_cutoff():
    promised = NOW
    penalty = home_time_penalty_cents(promised, NOW + timedelta(hours=24), hard_cutoff_hours=24, weights=WEIGHTS)
    assert penalty == WEIGHTS.home_time_prohibitive_cost_cents


def test_home_time_penalty_stays_prohibitive_beyond_the_cutoff_not_higher():
    promised = NOW
    penalty = home_time_penalty_cents(promised, NOW + timedelta(hours=48), hard_cutoff_hours=24, weights=WEIGHTS)
    assert penalty == WEIGHTS.home_time_prohibitive_cost_cents


def test_home_time_penalty_is_zero_when_no_promise_exists():
    assert home_time_penalty_cents(None, NOW + timedelta(hours=48), hard_cutoff_hours=24, weights=WEIGHTS) == 0


def test_fairness_penalty_is_positive_when_projected_miles_exceed_target():
    penalty = fairness_penalty_cents(projected_week_miles=2600, target_weekly_miles=2500, weights=WEIGHTS)
    assert penalty == 100 * WEIGHTS.fairness_cents_per_mile_deviation
    assert penalty > 0


def test_fairness_penalty_is_a_credit_when_projected_miles_fall_short_of_target():
    """Negative on purpose: assigning an under-utilized driver should be
    cheaper, not penalized — architecture §5's whole point."""
    penalty = fairness_penalty_cents(projected_week_miles=2000, target_weekly_miles=2500, weights=WEIGHTS)
    assert penalty == -500 * WEIGHTS.fairness_cents_per_mile_deviation
    assert penalty < 0


def test_fairness_penalty_is_zero_exactly_at_target():
    assert fairness_penalty_cents(projected_week_miles=2500, target_weekly_miles=2500, weights=WEIGHTS) == 0
