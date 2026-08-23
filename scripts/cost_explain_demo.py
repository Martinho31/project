"""Milestone 3 gate: explain_cost prints a human-readable dollar breakdown.
Prices one representative (truck, load) pairing — the kind of trip that hits
most of the 8 cost terms at once (a deadhead leg, a mid-trip reset, a driver
under their weekly target, a home-time promise at risk, and a good
destination market) so the report is worth reading, not just a smoke test.
"""
from datetime import datetime, timedelta, timezone

from dispatch.cost.config import CostWeights
from dispatch.cost.model import compute_cost_breakdown, explain_cost
from dispatch.cost.types import DriverPayBasis, DriverPayType, TripPricingInput
from dispatch.hos.types import TripLegEvent

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def main() -> None:
    inputs = TripPricingInput(
        deadhead_miles=18.0,
        loaded_miles=482.0,
        trip_events=[
            TripLegEvent(kind="DRIVE", driver_index=0, start_time=NOW, end_time=NOW),
            TripLegEvent(kind="RESET_10HR", driver_index=0, start_time=NOW, end_time=NOW),
            TripLegEvent(kind="DRIVE", driver_index=0, start_time=NOW, end_time=NOW),
        ],
        trip_end_time=NOW + timedelta(hours=21),
        revenue_cents=210_000,
        drivers=[
            DriverPayBasis(
                pay_type=DriverPayType.PER_MILE,
                pay_rate_cents=62,
                drive_seconds=10 * 3600,
                home_time_promised_by=NOW + timedelta(hours=18),  # trip ends 3h past the promise
                current_week_miles_before_trip=1900,
                target_weekly_miles=2500,
            )
        ],
        destination_dwell_p50_minutes=None,  # no facility_dwell_stats data yet for this stop
        will_miss_preferred_window=False,
        destination_value_index=118,  # a hot market — good repositioning
    )

    breakdown = compute_cost_breakdown(inputs, cost_per_mile_cents=68, weights=CostWeights())
    explain_cost(breakdown, label="Truck 7 -> Load 4832 (MSP -> CHI)")


if __name__ == "__main__":
    main()
