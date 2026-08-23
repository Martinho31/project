"""The cost model (architecture §5). Every term is a small pure function
returning integer cents; `compute_cost_breakdown` assembles them into a
labelled dict whose values sum exactly to the total (invariant 5 — no floats
for money, ever). Nothing here calls simulate_trip or a RouteProvider — it
prices the ledger Milestones 1 and 2 already produced (see
dispatch.cost.types.TripPricingInput).
"""


from datetime import datetime

from dispatch.cost.config import CostWeights
from dispatch.cost.types import DriverPayType, TripPricingInput
from dispatch.hos.types import TripLegEvent

_REST_EVENT_COST_ATTR = {
    "RESET_10HR": "reset_10hr_cost_cents",
    "RESTART_34HR": "restart_34hr_cost_cents",
}


def deadhead_cost_cents(deadhead_miles: float, cost_per_mile_cents: int) -> int:
    return round(deadhead_miles * cost_per_mile_cents)


def driver_pay_cents(
    pay_type: DriverPayType, pay_rate_cents: int, total_trip_miles: float, drive_seconds: int, revenue_cents: int
) -> int:
    """Called once per crew member — the caller sums over the crew. PER_MILE
    and PERCENTAGE are paid on the whole trip (deadhead + loaded miles, or
    total revenue) regardless of who drove; HOURLY is paid on this driver's
    own driving time from the HOS ledger, since that's what they actually
    worked."""
    if pay_type == DriverPayType.PER_MILE:
        return round(pay_rate_cents * total_trip_miles)
    if pay_type == DriverPayType.HOURLY:
        return round(pay_rate_cents * drive_seconds / 3600)
    if pay_type == DriverPayType.PERCENTAGE:
        return round(revenue_cents * pay_rate_cents / 10_000)
    raise ValueError(f"unhandled DriverPayType: {pay_type!r}")


def expected_detention_cost_cents(dwell_p50_minutes: int | None, weights: CostWeights) -> int:
    """Stub per architecture §5: a static assumed dwell until
    facility_dwell_stats has enough real arrival/departure data for this
    facility/day/hour. `dwell_p50_minutes=None` means no row exists yet."""
    assumed = dwell_p50_minutes if dwell_p50_minutes is not None else weights.default_assumed_dwell_minutes
    billable_minutes = max(0, assumed - weights.free_time_minutes)
    return billable_minutes * weights.detention_cents_per_minute


def service_failure_cost_cents(will_miss_preferred_window: bool, weights: CostWeights) -> int:
    """A flat placeholder penalty, not a real P(failure) x loss estimate yet
    — there's no historical on-time data to fit a probability from. See
    docs/DECISIONS.md."""
    return weights.service_failure_penalty_cents if will_miss_preferred_window else 0


def rest_cost_cents(events: list[TripLegEvent], weights: CostWeights) -> int:
    """architecture §5: "a mid-trip 10-hr reset is expensive — price it."
    BREAK_30MIN has no separate line: it's already reflected in hourly
    driver pay, and has no marginal cost for per-mile drivers."""
    total = 0
    for e in events:
        attr = _REST_EVENT_COST_ATTR.get(e.kind)
        if attr is not None:
            total += getattr(weights, attr)
    return total


def repositioning_value_cents(value_index: int | None, weights: CostWeights) -> int:
    """architecture §5: "− repositioning_value(destination)" — the value
    itself is positive when the destination market is good (value_index
    above the neutral 100), so its CONTRIBUTION to total cost is negative
    (a credit). `value_index=None` (no market_values row yet) is treated as
    neutral, not penalized — this is the seam for a learned value function
    later (§5, "v3"), not built here."""
    if value_index is None:
        return 0
    return -(value_index - 100) * weights.repositioning_cents_per_index_point


def home_time_penalty_cents(
    promised_by: datetime | None, trip_end_time: datetime, hard_cutoff_hours: int, weights: CostWeights
) -> int:
    """Escalates (quadratically) as the projected trip end pushes past the
    promise, then becomes a prohibitive-but-finite cost at the hard cutoff
    (Settings.home_time_hard_cutoff_hours) — never literal infinity, so the
    solver can still pick this if truly nothing else is feasible, but never
    will by accident."""
    if promised_by is None or trip_end_time <= promised_by:
        return 0
    hours_late = (trip_end_time - promised_by).total_seconds() / 3600
    if hours_late >= hard_cutoff_hours:
        return weights.home_time_prohibitive_cost_cents
    return round(weights.home_time_penalty_cents_per_hour_late_squared * hours_late**2)


def fairness_penalty_cents(projected_week_miles: int, target_weekly_miles: int, weights: CostWeights) -> int:
    """Positive (a real penalty) when this assignment pushes the driver over
    their weekly target; negative (a credit) when it brings an under-utilized
    driver closer to target — making them cheaper to assign is the point
    (architecture §5)."""
    deviation = projected_week_miles - target_weekly_miles
    return round(deviation * weights.fairness_cents_per_mile_deviation)


def compute_cost_breakdown(
    inputs: TripPricingInput, cost_per_mile_cents: int, weights: CostWeights, home_time_hard_cutoff_hours: int = 24
) -> dict[str, int]:
    """Assembles all 8 architecture §5 terms into a labelled dict. Every
    value is integer cents; `sum(breakdown.values())` IS the total cost —
    there is no separate total to keep in sync (invariant 5).

    `home_time_hard_cutoff_hours` defaults to match Settings' default (see
    dispatch/config.py) but is taken as an explicit parameter rather than
    read from global settings here, so this module stays pure and testable
    without any runtime/env-var coupling — the caller (Milestone 4) is
    responsible for passing the configured value through.
    """
    total_miles = inputs.deadhead_miles + inputs.loaded_miles

    return {
        "deadhead_cents": deadhead_cost_cents(inputs.deadhead_miles, cost_per_mile_cents),
        "driver_pay_cents": sum(
            driver_pay_cents(d.pay_type, d.pay_rate_cents, total_miles, d.drive_seconds, inputs.revenue_cents)
            for d in inputs.drivers
        ),
        "detention_cents": expected_detention_cost_cents(inputs.destination_dwell_p50_minutes, weights),
        "service_failure_cents": service_failure_cost_cents(inputs.will_miss_preferred_window, weights),
        "rest_cents": rest_cost_cents(inputs.trip_events, weights),
        "repositioning_value_cents": repositioning_value_cents(inputs.destination_value_index, weights),
        "home_time_penalty_cents": sum(
            home_time_penalty_cents(d.home_time_promised_by, inputs.trip_end_time, home_time_hard_cutoff_hours, weights)
            for d in inputs.drivers
        ),
        "fairness_penalty_cents": sum(
            fairness_penalty_cents(d.current_week_miles_before_trip + total_miles, d.target_weekly_miles, weights)
            for d in inputs.drivers
        ),
    }


def explain_cost(breakdown: dict[str, int], label: str = "") -> str:
    """Milestone 3 gate: a human-readable dollar breakdown. Prints it (so
    it's usable interactively) and returns the same string (so it's
    testable)."""
    header = f"Cost breakdown{f' - {label}' if label else ''}"
    lines = [header, "-" * len(header)]
    for name, cents in breakdown.items():
        lines.append(f"  {name:32s} {cents / 100:>12,.2f}")
    lines.append("  " + "-" * 44)
    lines.append(f"  {'TOTAL':32s} {sum(breakdown.values()) / 100:>12,.2f}")
    report = "\n".join(lines)
    print(report)
    return report
