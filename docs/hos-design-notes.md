# HOS engine design notes (Milestone 1)

Written during the design review before implementation; kept as the reference
for *why* the code is shaped the way it is. See `docs/DECISIONS.md` for the
parameter/scoping decisions this implies.

## Module layout

```
src/dispatch/hos/
  types.py      # dependency-free domain types: DutyStatus, SleeperSplitState,
                # AppointmentType, InfeasibilityReason, LatLon, TripStop, TripLegEvent
  clock.py      # HosClock — the single state-transition primitive
  simulate.py   # split_drive_into_segments (rest insertion) + simulate_trip (outer loop)
```

No module here imports SQLAlchemy, directly or transitively. `dispatch/db/models/enums.py`
imports and re-exports the four enums from `dispatch.hos.types` rather than
redefining them — the persistence layer depends on the domain layer, not the
other way around.

## Deviation from architecture §4.2's pseudocode

§4.2 accumulates dollar cost (`restCost`, `detentionRisk`, mileage × rate,
driver pay) inside `simulateTrip`. This implementation does not: `simulate_trip`
returns a factual ledger (`Feasible.events: list[TripLegEvent]`, plus arrival/
departure times and end clocks) with no pricing in it. Milestone 3's cost
model prices that ledger afterward. Rationale: Milestone 1's gate is HOS
correctness at >95% coverage — mixing in pricing config would make every HOS
test double as a pricing test and break the two milestones' independent
verifiability. Nothing is lost; the ledger has strictly more information than
a running total would.

## The rule table `HosClock.advance()` encodes

| status | duration | drive | window | break-timer | cycle |
|---|---|---|---|---|---|
| `D` | any | −t | −t | −t | −t |
| `ON` | any | unchanged | −t | reset to 8h if t≥30min, else unchanged | −t |
| `OFF`/`SB` | <30min | unchanged | −t | unchanged | unchanged |
| `OFF`/`SB` | 30min–<10h | unchanged | −t | reset to 8h | unchanged |
| `OFF`/`SB` | ≥10h | reset to 11h | reset to 14h | reset to 8h | unchanged |
| `OFF`/`SB` | ≥34h | reset to 11h | reset to 14h | reset to 8h | reset to 70h (or 60h) |

This is what makes "a 3-hour off-duty break doesn't extend the 14-hour
window" and "waiting on-duty-not-driving does burn the window" both true: the
window decrements during *every* status, and only a genuinely qualifying
rest (≥10h or ≥34h) resets anything.

## Sleeper-berth splits

Scoped to exactly the two named pairings (8/2, 7/3) — not the fully
generalized "any ≥7h + ≥2h summing to ≥10h" reading of 49 CFR 395.1(g), which
is itself where ELD vendors disagree. `HosClock.apply_sleeper_split_pair(a, b)`
is an atomic operation applied once both periods of a pair are known; per
FMCSA guidance the two periods *and the time between them* are excluded from
the 14/11-hour calculation, so the result is identical to a plain qualifying
reset (drive/window/break restored, cycle untouched).

The automatic rest-inserter (`split_drive_into_segments`) never elects a
split on its own — only 30-minute breaks, 10-hour resets, and 34-hour
restarts. Electing a split is a driver/dispatcher choice reflected in
already-logged ELD data, not something a route planner should invent.

## Team drivers

`simulate_trip` operates on a crew (`list[HosClock]`, 1 or 2 entries) with one
active driver. When the active driver's `drivable_now` hits zero, the
leg-splitter first checks whether a co-driver has capacity and switches
instead of inserting a rest; only if no one can drive does the truck actually
stop (all crew members rest). Driver handoff is modeled as instantaneous — a
known simplification, not hidden.

## Adverse driving conditions

`simulate_trip(..., adverse_conditions=True)` adds 2h to drive/window on a
*working copy* of the crew's clocks for that call only; the caller's actual
`HosClock` objects are never mutated. `Feasible.used_adverse_conditions`
records whether the flag was used, for audit — it must never be set
automatically.

## Known gap: FMCSA ETHOS cross-validation not yet performed

The build prompt calls for ~30 duty-status scenarios run through FMCSA's
ETHOS tool (`eld.fmcsa.dot.gov/HOSRuleTool`) as an independent check,
committed as fixtures with provenance. This requires a human (or a session
with real browser access) to actually operate that external tool — it hasn't
been done. The golden suite in `tests/hos/` covers the same scenarios
structurally; ETHOS cross-checking remains an open action item before this
milestone is fully closed out, not something skipped by choice.
