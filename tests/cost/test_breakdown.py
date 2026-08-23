"""compute_cost_breakdown + explain_cost — the Milestone 3 gate: breakdown
sums to total exactly, and explain_cost prints a readable dollar breakdown."""
from datetime import datetime, timedelta, timezone

from dispatch.cost.config import CostWeights
from dispatch.cost.model import (
    compute_cost_breakdown,
    deadhead_cost_cents,
    driver_pay_cents,
    explain_cost,
    expected_detention_cost_cents,
    fairness_penalty_cents,
    home_time_penalty_cents,
    repositioning_value_cents,
    rest_cost_cents,
    service_failure_cost_cents,
)
from dispatch.cost.types import DriverPayBasis, DriverPayType, TripPricingInput
from dispatch.hos.types import TripLegEvent

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
WEIGHTS = CostWeights()


def solo_inputs(**overrides) -> TripPricingInput:
    base = dict(
        deadhead_miles=25.0,
        loaded_miles=410.0,
        trip_events=[
            TripLegEvent(kind="DRIVE", driver_index=0, start_time=NOW, end_time=NOW),
            TripLegEvent(kind="RESET_10HR", driver_index=0, start_time=NOW, end_time=NOW),
            TripLegEvent(kind="DRIVE", driver_index=0, start_time=NOW, end_time=NOW),
        ],
        trip_end_time=NOW + timedelta(hours=20),
        revenue_cents=185_000,
        drivers=[
            DriverPayBasis(
                pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, drive_seconds=9 * 3600,
                home_time_promised_by=None, current_week_miles_before_trip=2000, target_weekly_miles=2500,
            )
        ],
        destination_dwell_p50_minutes=None,
        will_miss_preferred_window=False,
        destination_value_index=110,
    )
    base.update(overrides)
    return TripPricingInput(**base)


def test_breakdown_sums_exactly_to_the_total_for_a_solo_trip():
    """Milestone 3 gate: assert breakdown sums to total exactly, verified
    against each term function computed independently — not a tautology."""
    inputs = solo_inputs()
    breakdown = compute_cost_breakdown(inputs, cost_per_mile_cents=65, weights=WEIGHTS)
    total_miles = inputs.deadhead_miles + inputs.loaded_miles
    driver = inputs.drivers[0]

    expected = {
        "deadhead_cents": deadhead_cost_cents(inputs.deadhead_miles, 65),
        "driver_pay_cents": driver_pay_cents(
            driver.pay_type, driver.pay_rate_cents, total_miles, driver.drive_seconds, inputs.revenue_cents
        ),
        "detention_cents": expected_detention_cost_cents(inputs.destination_dwell_p50_minutes, WEIGHTS),
        "service_failure_cents": service_failure_cost_cents(inputs.will_miss_preferred_window, WEIGHTS),
        "rest_cents": rest_cost_cents(inputs.trip_events, WEIGHTS),
        "repositioning_value_cents": repositioning_value_cents(inputs.destination_value_index, WEIGHTS),
        "home_time_penalty_cents": home_time_penalty_cents(
            driver.home_time_promised_by, inputs.trip_end_time, 24, WEIGHTS
        ),
        "fairness_penalty_cents": fairness_penalty_cents(
            driver.current_week_miles_before_trip + total_miles, driver.target_weekly_miles, WEIGHTS
        ),
    }

    assert breakdown == expected
    assert sum(breakdown.values()) == sum(expected.values())
    assert all(isinstance(v, int) for v in breakdown.values())  # invariant 5: integer cents, never floats


def test_breakdown_contains_one_entry_per_cost_term():
    breakdown = compute_cost_breakdown(solo_inputs(), cost_per_mile_cents=65, weights=WEIGHTS)
    expected_terms = {
        "deadhead_cents", "driver_pay_cents", "detention_cents", "service_failure_cents",
        "rest_cents", "repositioning_value_cents", "home_time_penalty_cents", "fairness_penalty_cents",
    }
    assert set(breakdown.keys()) == expected_terms


def test_breakdown_sums_exactly_for_a_team_trip_with_two_drivers():
    """Team pay, home-time, and fairness terms must each sum across the
    crew — this is the case most likely to silently drop a driver's term."""
    inputs = solo_inputs(
        drivers=[
            DriverPayBasis(
                pay_type=DriverPayType.HOURLY, pay_rate_cents=2500, drive_seconds=6 * 3600,
                home_time_promised_by=NOW + timedelta(hours=5), current_week_miles_before_trip=1800,
                target_weekly_miles=2500,
            ),
            DriverPayBasis(
                pay_type=DriverPayType.HOURLY, pay_rate_cents=2400, drive_seconds=3 * 3600,
                home_time_promised_by=None, current_week_miles_before_trip=2600,
                target_weekly_miles=2500,
            ),
        ]
    )
    breakdown = compute_cost_breakdown(inputs, cost_per_mile_cents=65, weights=WEIGHTS)

    total_miles = inputs.deadhead_miles + inputs.loaded_miles
    expected_driver_pay = round(2500 * 6) + round(2400 * 3)
    assert breakdown["driver_pay_cents"] == expected_driver_pay

    # driver 1 is late against their promise, driver 2 has none — only driver 1 contributes
    assert breakdown["home_time_penalty_cents"] > 0

    # driver 1 under target (credit), driver 2 over target (penalty) after adding total_miles
    expected_fairness = round((1800 + total_miles - 2500) * WEIGHTS.fairness_cents_per_mile_deviation) + round(
        (2600 + total_miles - 2500) * WEIGHTS.fairness_cents_per_mile_deviation
    )
    assert breakdown["fairness_penalty_cents"] == expected_fairness
    assert isinstance(sum(breakdown.values()), int)


def test_explain_cost_prints_every_term_and_the_total(capsys):
    breakdown = compute_cost_breakdown(solo_inputs(), cost_per_mile_cents=65, weights=WEIGHTS)

    report = explain_cost(breakdown, label="Truck 7 -> Load 4832")

    captured = capsys.readouterr()
    assert "Truck 7 -> Load 4832" in report
    assert "Truck 7 -> Load 4832" in captured.out
    for term in breakdown:
        assert term in report
    assert "TOTAL" in report
    total_dollars = sum(breakdown.values()) / 100
    assert f"{total_dollars:,.2f}" in report
