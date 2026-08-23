"""Every dollar-weight in the cost model, in one place. These are strategy
decisions a non-engineer should be able to find and argue about — each one
carries a comment on the business question it encodes, per the build prompt.
None of these are learned; §5's "v3: a learned value function" seam is
`destination_value_index` in TripPricingInput, not anything here.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class CostWeights:
    # DETENTION — "How much free time does a facility typically give before
    # charging, and what does an hour of a truck sitting idle cost us?"
    # Both are placeholders until facility_dwell_stats has real arrival data
    # (architecture §5's detention model); default_assumed_dwell_minutes is
    # only used when no stats row exists yet for that facility/day/hour.
    free_time_minutes: int = 120
    default_assumed_dwell_minutes: int = 60
    detention_cents_per_minute: int = 67  # ≈ $40/hr of idle truck time

    # SERVICE FAILURE — "What does a late/missed appointment cost us in late
    # fees plus customer goodwill, until we have real loss data per lane?"
    service_failure_penalty_cents: int = 50_000  # $500 flat, a business judgment call

    # REST — "What is a lost operating day worth in forgone revenue?"
    reset_10hr_cost_cents: int = 40_000  # $400 — a mid-trip 10-hour reset ≈ a lost revenue day
    restart_34hr_cost_cents: int = 120_000  # $1,200 — worse: a lost day AND misses tomorrow's freight

    # REPOSITIONING — "How many dollars is one point of market-value-index
    # worth?" value_index is centered at 100 (neutral); this converts index
    # points to cents. Hand-set until a learned value function replaces it
    # (architecture §5, "v3").
    repositioning_cents_per_index_point: int = 500  # $5 per point

    # HOME TIME — "How aggressively do we penalize lateness against a
    # promised-home-time, and at what point is it effectively non-negotiable?"
    # Escalates (quadratically) up to Settings.home_time_hard_cutoff_hours,
    # then jumps to a prohibitive-but-finite cost so the solver only blows
    # the promise when every other option is worse, never automatically.
    home_time_penalty_cents_per_hour_late_squared: int = 5_000
    home_time_prohibitive_cost_cents: int = 10_000_000  # $100,000 — "never do this"

    # FAIRNESS — "How many dollars per mile of deviation from a driver's
    # weekly target do we charge (over target) or credit (under target)?"
    # Negative when under target on purpose: it makes assigning an
    # under-utilized driver cheaper, which is the whole point (architecture
    # §5: "persistent under-assignment is how good drivers decide to leave").
    fairness_cents_per_mile_deviation: int = 3
