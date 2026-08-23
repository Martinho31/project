# Trucking Dispatch System — Architecture v2

> Revision of the original "closest available truck" design. The infrastructure in v1
> was sound; the decision logic was not. This version keeps the modular monolith,
> the two-stage filter, and the audit trail, and replaces the greedy nearest-truck
> matcher with a constrained batch optimizer.

---

## 0. Scope and assumptions

This document assumes an **asset-based carrier**: you own the tractors, you employ
or contract the drivers, and dispatch *assigns* work rather than auctioning it.
Section 14 covers what changes if you are a **brokerage** matching loads to
third-party capacity. Nearly every decision below forks on that distinction, so
settle it before writing code.

Starting scale assumption: **50–150 power units, 100–500 loads/day, US domestic,
FMCSA property-carrying HOS rules.**

---

## 1. What changed from v1, and why

| v1 | v2 | Reason |
|---|---|---|
| Greedy: pick closest eligible truck per load | Batch min-cost assignment over a rolling horizon | Greedy strands loads that only one truck can legally cover |
| `filterByDriverAvailability()` as a boolean | Forward HOS clock simulation across the whole trip | Legal reachability, not current idleness, is the real constraint |
| Rank by distance/ETA to pickup | Minimize total dollar cost, including where the truck ends up | Deadhead to pickup is a small share of the economics |
| `status = 'AVAILABLE'` | Projected availability over the next 12–24h | A truck delivering in 3 hours beats an empty truck 200 miles away |
| Truck row owns driver + equipment | Driver, tractor, and trailer as separate assets | They decouple constantly (drop-and-hook, trailer pools, team drivers) |
| Load = pickup + delivery | Load = ordered list of stops | Multi-stop is normal, not an edge case |
| Offer → wait 2 min → next truck | Direct assignment (asset) / parallel offer with TTL holds (brokerage) | Sequential waterfall costs 10 minutes on five declines |
| Google/Mapbox routing | Truck-legal routing (PC\*MILER / Trimble) | Consumer routers send 13'6" trailers under 12' bridges, and mileage drives billing |
| Kafka, microservices, PostGIS at 50 trucks | Single Postgres transaction, solver as one service | Complexity budget belongs in the decision logic |
| No measurement plan | Shadow mode → advisory → scoped auto-dispatch | Override rate is the only honest signal that this works |

---

## 2. Core concept: dispatch is an assignment problem

Stop thinking "for each load, find a truck." Think:

> Every 60 seconds, given all trucks that will be free in the planning horizon and
> all loads that need covering in that horizon, produce the set of pairings that
> minimizes total cost — subject to hard legal and physical feasibility.

```text
                        ┌─────────────────────────────────┐
                        │      DISPATCH CYCLE (60s)       │
                        └─────────────────────────────────┘
                                      │
          ┌───────────────────────────┼──────────────────────────┐
          ▼                           ▼                          ▼
 ┌─────────────────┐        ┌──────────────────┐       ┌──────────────────┐
 │  Supply Builder │        │  Demand Builder  │       │   Cost Inputs    │
 │                 │        │                  │       │                  │
 │ Projected truck │        │ Loads with       │       │ Truck-legal      │
 │ availability:   │        │ pickup in        │       │ distance matrix  │
 │ where + when    │        │ horizon, plus    │       │ Market values    │
 │ each unit frees │        │ at-risk loads    │       │ Driver pay rates │
 └────────┬────────┘        └────────┬─────────┘       └────────┬─────────┘
          │                          │                          │
          └──────────────┬───────────┴──────────────────────────┘
                         ▼
              ┌─────────────────────────┐
              │   FEASIBILITY ORACLE    │   ← the hard part
              │                         │
              │ For each (truck, load): │
              │  simulate the trip      │
              │  under HOS + windows.   │
              │  Feasible? Cost?        │
              └───────────┬─────────────┘
                          ▼
              ┌─────────────────────────┐
              │  MIN-COST MATCHING      │
              │  (Hungarian / MCMF)     │
              │                         │
              │  incl. "leave           │
              │  uncovered" option      │
              └───────────┬─────────────┘
                          ▼
              ┌─────────────────────────┐
              │  PLAN DIFF + COMMIT     │
              │  one Postgres txn       │
              └───────────┬─────────────┘
                          ▼
        ┌─────────────────┴──────────────────┐
        ▼                                    ▼
  Dispatcher review                    Driver notification
  (advisory mode)                      (auto mode)
```

**Why batching matters — the canonical failure:**

```text
            Load A (dry van, MSP→CHI)      Load B (hazmat, MSP→DSM)
                     │                              │
Truck 7  (hazmat) ───┤ 8 mi                         ├─── 20 mi
Truck 12 (no endt.) ─┤ 30 mi                        │    INELIGIBLE

GREEDY:  A processed first → takes Truck 7 (closest) → B uncovered
OPTIMAL: A → Truck 12 (30 mi deadhead), B → Truck 7 → both covered
```

Greedy saved 22 deadhead miles and lost an entire load. At 50 trucks and 100
loads, Hungarian matching runs in single-digit milliseconds. There is no
performance argument for greedy at this scale.

---

## 3. Domain model

v1 collapsed three assets into one `trucks` row. Separate them.

```text
        ┌──────────┐        ┌──────────┐        ┌──────────┐
        │  DRIVER  │        │ TRACTOR  │        │ TRAILER  │
        │          │        │          │        │          │
        │ CDL      │        │ VIN      │        │ type     │
        │ endorse. │        │ ELD id   │        │ capacity │
        │ domicile │        │ position │        │ dims     │
        │ HOS clock│        │ fuel eff │        │ position │
        │ home due │        │          │        │ reefer?  │
        └────┬─────┘        └────┬─────┘        └────┬─────┘
             │                   │                   │
             └─────────┬─────────┴─────────┬─────────┘
                       ▼                   ▼
                ┌─────────────┐     ┌──────────────┐
                │   POWER     │     │  TRAILER     │
                │   UNIT      │     │  POOL        │
                │ driver+     │     │ unattached   │
                │ tractor     │     │ trailers at  │
                │ (+ trailer) │     │ customer /   │
                └──────┬──────┘     │ yard sites   │
                       │            └──────────────┘
                       ▼
              the actual unit of supply
```

Consequences you cannot skip:

- **Equipment type belongs to the trailer**, not the tractor. A tractor pulling a
  dry van today pulls a reefer tomorrow.
- **Endorsements belong to the driver.** Hazmat, tanker, doubles/triples, TWIC.
  A load requiring hazmat is infeasible for a hazmat-endorsed truck with a
  non-endorsed driver, and v1's schema cannot even express that.
- **Team drivers** are two drivers on one tractor. Their HOS math is entirely
  different (one drives while the other accrues sleeper-berth rest), which makes
  them the right answer for long expedited runs and the wrong answer for short
  regional work. Model `power_unit.driver_ids` as a set, not a scalar.
- **Drop-and-hook** means a plan may include "pick up trailer 4471 from the pool
  at the Eagan yard" as a stop. If trailers aren't first-class, you can't plan it.

### Loads are stop sequences

```text
Load 4832
├── Stop 1  PICKUP    ABC Mfg, Minneapolis MN   appt 10:00–12:00  service 45m
├── Stop 2  PICKUP    Delta Co, Eagan MN        FCFS 08:00–16:00  service 30m
├── Stop 3  DELIVERY  Retailer DC, Madison WI   appt 06:00 strict service 90m
└── Stop 4  DELIVERY  Retailer DC, Chicago IL   appt 14:00–16:00  service 60m

requirements: dry van 53', 42,000 lb, no endorsements, driver-unload = false
```

`appointment_type` matters as much as the window: a strict appointment you miss
means a reschedule (often next day); FCFS means you queue. Model at minimum
`STRICT | WINDOW | FCFS`.

---

## 4. The feasibility oracle

This is the component v1 reduced to `filterByDriverAvailability(candidates)`.
It is the most important code you will write, and it is not a filter — it is a
simulation.

### 4.1 What HOS actually requires

For US property-carrying drivers:

| Rule | Limit | Resets on |
|---|---|---|
| Driving limit | 11 hours | 10 consecutive hours off duty |
| On-duty window | 14 hours (not extendable by breaks) | 10 consecutive hours off duty |
| Break | 30 min non-driving after 8 cumulative driving hours | taking the break |
| Cycle | 60 hrs/7 days or 70 hrs/8 days | 34-hour restart |
| Sleeper split | 8/2 or 7/3 pairing; neither period counts against the 14 | — |
| Adverse conditions | +2 hrs driving and window | — (use sparingly, it is audited) |

Track per driver, sourced from the ELD:

```text
hos_clock
─────────────────────────────
driver_id
drive_seconds_remaining        -- against the 11
window_seconds_remaining       -- against the 14
seconds_until_break_required   -- against the 8
cycle_seconds_remaining        -- against the 70/8
sleeper_split_state            -- NONE | FIRST_PERIOD_BANKED
current_duty_status            -- OFF | SB | D | ON
as_of                          -- freshness matters, see 4.3
```

### 4.2 The simulation

Do not ask "does this driver have hours." Ask "can this driver legally complete
this trip on time." Roll the clock forward:

```text
function simulateTrip(powerUnit, load, now) -> Feasibility

    clock  = powerUnit.hosClock.projectTo(now)
    cursor = powerUnit.projectedFreeAt         # time
    at     = powerUnit.projectedFreeLocation   # place
    cost   = 0

    for stop in [deadheadTo(load.stops[0])] + load.stops:

        legDrive = truckLegalDriveTime(at, stop.location)
        legMiles = truckLegalMiles(at, stop.location)

        # insert legally required rest inside the leg
        segments = splitLegAroundRequiredRest(legDrive, clock)

        for seg in segments:
            if seg.type == DRIVE:
                if seg.duration > clock.driveRemaining:  return INFEASIBLE(HOS_DRIVE)
                if seg.duration > clock.windowRemaining: return INFEASIBLE(HOS_WINDOW)
                clock.consumeDriving(seg.duration)
                cursor += seg.duration
            else:                                   # 30-min break or 10-hr reset
                clock.applyRest(seg)
                cursor += seg.duration
                cost   += restCost(seg)             # a 10-hr reset mid-trip is expensive

        # appointment feasibility
        if stop.appointmentType == STRICT and cursor > stop.apptTime:
            return INFEASIBLE(MISSED_APPOINTMENT)
        if cursor < stop.windowStart:
            waitTime = stop.windowStart - cursor
            cursor  += waitTime
            cost    += detentionRisk(stop, waitTime)
            # note: on-duty-not-driving waiting still burns the 14-hour window

        clock.consumeOnDuty(stop.serviceTime)
        cursor += stop.serviceTime
        at      = stop.location
        cost   += legMiles * variableCostPerMile + driverPay(legMiles, legDrive)

    return FEASIBLE(cost, arrivalTimes, endLocation=at, endTime=cursor, endClock=clock)
```

Two things fall out of this that v1 could not see:

1. A truck 5 miles from the shipper whose driver has 40 minutes of drive time left
   is **infeasible** for a 400-mile run. Distance told you nothing.
2. The simulation returns `endLocation`, `endTime`, and `endClock` — which is
   exactly what you need to plan the *next* load for that truck. Feasibility and
   pre-planning are the same computation.

### 4.3 Location and clock freshness

v1 stored `last_location_update` and never read it. Rules:

- Reject positions older than **10 minutes** for a moving unit as authoritative.
- Between pings, **dead-reckon** along the planned route rather than treating the
  last ping as truth. A 40-minute-old position on a truck doing 65 mph is 43 miles
  of error, which is larger than most of the deadhead differences you are
  optimizing over.
- **The ELD is the source of truth for duty status**, not a `status` enum you
  maintain in your own database. Samsara, Motive, and Omnitracs all expose HOS
  clocks via API. Your internal status field is a cache and should be treated as
  one.
- Log clock staleness. If ELD sync lags, degrade to advisory mode rather than
  auto-dispatching on stale hours.

---

## 5. The objective function

v1's score — `Distance + ETA + Equipment + Driver Hours + Availability + Cost = 92`
— is unfalsifiable. It has no units, so the weights can never be argued about with
evidence, and nobody can explain a decision to a driver.

**Denominate everything in dollars.** Then "closest truck wins" becomes a special
case where you set the non-distance terms to zero, and every tradeoff is explicit.

```text
Cost(truck, load) =

    deadhead_miles × variable_cost_per_mile        # fuel, tires, maintenance
  + driver_pay(deadhead + loaded miles, hours)     # per-mile, hourly, or percentage
  + E[detention_cost]                              # by facility history, see below
  + P(service_failure) × service_failure_penalty   # late fee + customer LTV damage
  + rest_cost                                      # mid-trip 10-hr reset ≈ lost revenue day
  − repositioning_value(destination)               # ← the term v1 omits entirely
  + home_time_penalty(driver, trip_end_time)
  + fairness_penalty(driver_week_miles vs target)
```

### Repositioning value

Deadhead to pickup is typically 5–10% of trip economics. Where the truck *ends up*
is worth far more. A load into a freight desert strands the asset for a day; a load
into a dense origin market sets up the next three days.

Start crude and improve:

- **v1 of the term:** a static table of market values by DAT KMA (Key Market Area),
  hand-set from load-to-truck ratios. Roughly 135 KMAs; a spreadsheet is fine.
- **v2:** rolling 30-day average of your own realized revenue-per-loaded-mile on
  outbound loads from each KMA.
- **v3:** a learned value function — expected discounted profit of a truck idle in
  region *r* at time *t*. This is where machine learning genuinely belongs in this
  system, and note that it belongs in *estimating a term*, not in *making the
  decision*.

### Detention

Detention is predictable per facility and almost nobody models it. Log actual
arrival-to-departure time at every stop from the ELD. After a few months you have
an empirical distribution per `facility_id × day_of_week × hour`. A shipper with a
median 3.5-hour dwell should be priced accordingly, and the number is also
excellent leverage in customer negotiations.

### Home time and fairness

Trucking runs roughly 90% annual driver turnover at large truckload carriers.
A system that maximizes utilization while quietly breaking home-time promises will
make that worse, and replacing a driver costs multiples of the empty miles you
saved. Make it a hard-ish constraint:

- `home_time_promised_by` on the driver record; escalating penalty as the projected
  trip end pushes past it, becoming effectively infinite 24 hours past.
- Track weekly paid miles per driver against target. Persistent under-assignment is
  how good drivers decide to leave, and it is invisible unless you measure it.

---

## 6. The matching engine

### 6.1 Structure

```text
        LOADS (columns)                    Cost matrix in dollars.
        L1     L2     L3     Ø             Ø column = leave truck idle
      ┌──────┬──────┬──────┬──────┐        Ø row    = leave load uncovered,
  T1  │ 412  │  ∞   │ 890  │  0   │                  cost = purchased-transport
      ├──────┼──────┼──────┼──────┤                  price or margin forgone
  T2  │ 505  │ 380  │  ∞   │  0   │
      ├──────┼──────┼──────┼──────┤        ∞ = infeasible per §4.
  T3  │  ∞   │ 610  │ 720  │  0   │        Never "expensive" — infeasible.
      ├──────┼──────┼──────┼──────┤        A hazmat load on a non-endorsed
  Ø   │ 2100 │ 1850 │ 2400 │      │        driver is not a $50,000 option,
      └──────┴──────┴──────┴──────┘        it is not an option.
```

Implementation, in order of increasing capability:

| Need | Tool |
|---|---|
| One truck ↔ one load, balanced | Hungarian — `scipy.optimize.linear_sum_assignment` |
| Unbalanced, uncovered-load penalties | Min-cost max-flow — OR-Tools `SimpleMinCostFlow` |
| Multi-load-per-truck sequencing, LTL consolidation | OR-Tools routing (VRPTW) or column generation |

Start with min-cost flow. It handles the unbalanced case natively, expresses
"leave uncovered" as a real option with a real price, and solves 150×500 instantly.

### 6.2 Rolling horizon and pre-planning

The single largest practical gain over v1: **do not restrict supply to
`status = 'AVAILABLE'`.**

```text
NOW          +2h          +4h          +6h          +8h
 │            │            │            │            │
 ├─ Truck 12 EMPTY, Rochester ───────────────────────────► available now
 │
 ├─ Truck 27 LOADED ──delivers Eau Claire 13:40──► available 14:40 @ EAU
 │
 ├─ Truck 31 LOADED ──delivers Duluth 16:10─────────────► available 17:10 @ DLH
 │
 └─ Load 4901: pickup Eau Claire, window 15:00–17:00

Greedy on current availability: Truck 12 (100 mi deadhead from Rochester).
Rolling horizon: Truck 27 (0 mi deadhead, frees 20 min before window opens).
```

Supply = every power unit whose projected free time falls inside the horizon,
with its projected free *location* and projected *clock state* — all three of
which the §4 simulation already returns for its current trip.

Horizon of **12–24 hours** is a reasonable start. Longer horizons plan better but
churn more as reality diverges.

### 6.3 Plan stability

Re-solving every 60 seconds means the optimal plan changes constantly. Uncommitted
churn is invisible; committed churn destroys driver trust.

- **Tentative** assignments (not yet communicated) may be freely revised.
- **Committed** assignments (driver notified) carry a large switching penalty in
  the cost matrix — high enough that only a genuinely broken plan overrides them.
- Never un-assign a driver who is already en route to pickup without a human in
  the loop and an explanation delivered to the driver.

---

## 7. Concurrency

v1's `SELECT … FOR UPDATE` was the right instinct guarding the wrong window. The
race is not at write time — it is during the offer/hold period.

Batch matching mostly dissolves this: one solver run, one transaction, one writer,
no two loads can claim the same truck because the solver is a single decision.

What you still need:

```sql
-- soft reservation with TTL, required whenever an offer can be pending
ALTER TABLE power_units
  ADD COLUMN held_for_load_id BIGINT REFERENCES loads(id),
  ADD COLUMN held_until       TIMESTAMPTZ,
  ADD COLUMN hold_token       UUID;

-- claim: fails cleanly if someone else holds it or the hold is live
UPDATE power_units
   SET held_for_load_id = :load_id,
       held_until       = now() + interval '3 minutes',
       hold_token       = gen_random_uuid()
 WHERE id = :unit_id
   AND (held_until IS NULL OR held_until < now())
   AND status = 'AVAILABLE'
RETURNING hold_token;
```

- A **reaper** job clears holds orphaned by a crashed dispatch worker. Without it,
  a single crash removes trucks from supply until someone notices manually.
- **Idempotency keys** on assignment creation, so a retried worker cannot
  double-assign.
- The solver run itself takes an advisory lock (`pg_advisory_lock`) so two workers
  never plan concurrently against the same supply.

---

## 8. Data model

```sql
-- ── assets ────────────────────────────────────────────────────────────────
drivers(
  id, cdl_number, domicile_location, pay_type, pay_rate,
  endorsements TEXT[],              -- HAZMAT, TANKER, DOUBLES, TWIC
  home_time_promised_by TIMESTAMPTZ,
  target_weekly_miles INT,
  status                            -- ACTIVE | ON_LEAVE | TERMINATED
)

tractors(id, unit_number, eld_device_id, vin, cost_per_mile, status)

trailers(
  id, unit_number, equipment_type,  -- DRY_VAN | REEFER | FLATBED | TANKER ...
  length_ft, max_weight_lb, has_liftgate, temp_min_f, temp_max_f,
  current_location geography(Point,4326), current_tractor_id, status
)

power_units(                        -- the unit of supply
  id, tractor_id, trailer_id,
  driver_ids BIGINT[],              -- array supports team operations
  effective_from, effective_to
)

-- ── HOS, sourced from ELD, never authored by us ───────────────────────────
hos_clocks(
  driver_id PK, drive_seconds_remaining, window_seconds_remaining,
  seconds_until_break_required, cycle_seconds_remaining,
  sleeper_split_state, current_duty_status, as_of TIMESTAMPTZ
)

-- ── demand ────────────────────────────────────────────────────────────────
loads(
  id, customer_id, reference_number, status, revenue_cents,
  purchased_transport_cost_cents,   -- price of NOT covering it: the Ø-row cost
  created_at
)

stops(
  id, load_id, sequence, stop_type,           -- PICKUP | DELIVERY | TRAILER_SWAP
  facility_id, location geography(Point,4326),
  appointment_type,                            -- STRICT | WINDOW | FCFS
  window_start, window_end, service_time_minutes,
  weight_lb, driver_load BOOLEAN
)

load_requirements(
  load_id, equipment_type, min_length_ft, max_weight_lb,
  required_endorsements TEXT[], temp_f, team_required BOOLEAN
)

-- ── plans ─────────────────────────────────────────────────────────────────
assignments(
  id, load_id, power_unit_id, state,          -- TENTATIVE | OFFERED | COMMITTED
                                              -- | EN_ROUTE | COMPLETED | CANCELLED
  planned_cost_cents, actual_cost_cents,
  created_by,                                 -- SOLVER | DISPATCHER:{id}
  created_at, committed_at
)

assignment_stops(assignment_id, stop_id, planned_arrival, planned_departure,
                 actual_arrival, actual_departure)

-- ── learning and audit ────────────────────────────────────────────────────
dispatch_runs(id, ran_at, horizon_end, n_units, n_loads,
              solver_ms, total_cost_cents, mode)   -- SHADOW | ADVISORY | AUTO

dispatch_decisions(                            -- one row per matrix cell considered
  run_id, load_id, power_unit_id, feasible BOOLEAN,
  infeasibility_reason,                        -- HOS_DRIVE | MISSED_APPT | ENDORSEMENT ...
  cost_cents, cost_breakdown JSONB, chosen BOOLEAN
)

dispatcher_overrides(run_id, load_id, solver_unit_id, human_unit_id,
                     reason_code, notes, created_at)

facility_dwell_stats(facility_id, day_of_week, hour_bucket,
                     p50_minutes, p90_minutes, sample_size)

market_values(kma_code, as_of_date, value_index, source)

-- ── telemetry, partitioned, out of the transactional path ─────────────────
positions(tractor_id, recorded_at, location, speed_mph, heading, odometer)
  PARTITION BY RANGE (recorded_at);
```

Notes:

- `dispatch_decisions` is not optional. It is your shadow-mode dataset, your audit
  trail when a customer asks why their load was late, and your only way to answer
  "why didn't Truck 19 get this?" It is also cheap: a few hundred KB per run.
- `purchased_transport_cost_cents` is what makes the "leave uncovered" option
  priceable. If you don't know what brokering the load out costs, the optimizer
  cannot reason about coverage at all.
- **PostGIS is optional at 50 trucks.** A sequential scan over 50 rows takes
  microseconds. Add it when the table has thousands of rows or when you want
  proper geography types for correctness rather than speed.
- Consider TimescaleDB or plain monthly partitions for `positions`; do not let GPS
  history near your transactional tables.

---

## 9. Routing and distance

### Use truck-legal routing

Google Maps and Mapbox route cars. They will send a 13'6" trailer under a 12'
bridge, through a residential no-truck zone, or onto a road with a weight
restriction. Use **PC\*MILER (Trimble Maps)** or **HERE Truck Routing**. They
handle height, weight, length, axle, hazmat class, and toll-avoidance parameters.

There is a commercial dimension too: **carriers bill on PC\*MILER practical miles.**
If your dispatch mileage and your billing mileage come from different engines, your
margin math is wrong and your customer invoices will be disputed. Pick one mileage
source of truth for the whole company.

### Cost control on the distance matrix

A 150 × 500 matrix is 75,000 pairs per cycle, every 60 seconds. Naïvely that is
financially ruinous.

```text
      Layer 1 — Haversine prefilter
      Drop pairs beyond max plausible deadhead. Free, kills ~95%.
               │
               ▼
      Layer 2 — Cached matrix lookup
      Snap origin/destination to H3 cells (res 6, ≈3 km edge).
      Cache by (h3_from, h3_to, equipment_class), TTL 7 days for
      distance, 15 min for traffic-adjusted time.
               │
               ▼
      Layer 3 — Batch matrix API
      Remaining misses in one distance-matrix call, not N directions calls.
               │
               ▼
      Layer 4 — Self-hosted fallback
      OSRM or Valhalla with truck profile for non-billing estimates.
```

In practice a carrier runs the same few hundred lanes constantly, so cache hit
rates above 90% are normal after a week of warm-up.

---

## 10. Where an LLM agent belongs — and where it does not

You described this as a "dispatch agent," so this deserves an explicit answer.

### Do not let a language model choose the truck

The assignment decision must be deterministic, reproducible, explainable in dollars,
and auditable when the FMCSA or a customer asks. An LLM cannot guarantee HOS
compliance, cannot prove optimality, cannot be re-run to the same answer, and
cannot be defended in a deposition. Min-cost flow can do all four.

### Do let a language model handle everything around it

```text
   ┌────────────────────────────────────────────────────────────┐
   │  LLM LAYER — unstructured in, unstructured out             │
   │                                                            │
   │  • Load intake: parse rate confirmations, customer emails, │
   │    PDF tenders, and spreadsheet load lists into structured │
   │    loads + stops (human confirms before it hits the queue) │
   │  • Exception triage: "Truck 27 has been at the shipper     │
   │    3 hours" → draft the customer note, flag the downstream │
   │    delivery at risk                                        │
   │  • Explanation: "why did Load 4832 go to Truck 12?" →      │
   │    read dispatch_decisions, render the cost breakdown in   │
   │    plain language                                          │
   │  • Dispatcher Q&A over ops data (read-only, text-to-SQL    │
   │    against reporting views, never the write path)          │
   │  • Driver comms: draft, never send unreviewed              │
   └───────────────────────┬────────────────────────────────────┘
                           │ structured facts only
                           ▼
   ┌────────────────────────────────────────────────────────────┐
   │  DETERMINISTIC CORE — feasibility oracle + min-cost solver  │
   └────────────────────────────────────────────────────────────┘
```

The rule of thumb: **an LLM may read anything and draft anything, but it may not
be the last decision before an asset moves or a message reaches a customer.**
Intake parsing is where it pays for itself fastest — most small carriers have a
person retyping PDFs into a TMS all day.

---

## 11. Integration reality

The v1 diagram had a box labeled "Customer / TMS" that emitted loads. In practice,
integration and reconciliation will be more than half of your engineering effort.

| System | Protocol | Notes |
|---|---|---|
| ELD (Samsara, Motive, Omnitracs) | REST + webhooks | HOS clocks, positions, DVIR. **Non-negotiable dependency** |
| Customer EDI | X12 204/990/214/210 | 204 tender, 990 accept-decline, 214 status, 210 invoice. Usually via a VAN or SPS/Cleo |
| Load boards | DAT, Truckstop APIs | Backhaul capacity and market rate reference |
| Incumbent TMS | McLeod, Trimble TMW | You will likely coexist with one rather than replace it |
| Routing / mileage | PC\*MILER, HERE | Also the billing mileage source of truth |
| Fuel network | Comdata, EFS | Fuel-optimal stop planning is a later but real win |
| Notifications | FCM / APNs, SMS | SMS still matters — drivers change phones constantly |

Two hard-won points:

- **EDI 214 status messages are a customer SLA**, not a nicety. Missing them gets
  you removed from routing guides.
- **Build a reconciliation job from day one.** Your view of where a truck is and
  the ELD's view will diverge. Detect it, alarm on it, and never let the solver
  run on data that has silently drifted.

---

## 12. Rollout: earn the right to auto-dispatch

Do not ship this making decisions. Three phases, gated on evidence.

```text
  PHASE 1 — SHADOW  (4–8 weeks)
  Solver runs every cycle. Writes dispatch_decisions. Changes nothing.
  Dispatchers work exactly as before.
  ▸ Gate: mine every disagreement. Each one is either a missing constraint
    (fix the model) or a genuine improvement (evidence for phase 2).
    Expect the first two weeks to be almost entirely missing constraints —
    that customer who refuses Truck 44, the yard that closes at 15:00 on
    Fridays, the driver who cannot do NYC. This is the point of the phase.

  PHASE 2 — ADVISORY  (4–8 weeks)
  Dispatcher sees a ranked top-3 with dollar cost breakdown and a
  one-click accept. Human still decides.
  ▸ Gate: acceptance of the top recommendation above ~70%, and override
    reasons no longer clustering on a single missing constraint.

  PHASE 3 — SCOPED AUTO  (ongoing)
  Auto-dispatch a narrow slice: single-stop dry van, inside one region,
  above a confidence margin, during staffed hours. Everything else stays
  advisory. Widen the slice only as each segment's override rate drops.
  ▸ Always keep a manual override and a kill switch. Dispatchers will
    not trust a system they cannot stop.
```

### Metrics that matter

| Metric | Why |
|---|---|
| **Dispatcher override rate + reason codes** | The single most informative number you have. Rising override rate means the model is missing something real |
| Empty (deadhead) mile % | The headline efficiency number; industry ~10–15% |
| On-time pickup % / on-time delivery % | Customer-facing; drives routing-guide position |
| Loaded miles per truck per week | Asset productivity |
| Revenue and margin per truck per week | The number the owner actually cares about |
| Load coverage % (vs brokered out) | Did the optimizer find capacity you were leaving on the table |
| HOS violations and near-misses | Compliance. Should be zero, and near-misses are a leading indicator |
| Home-time promises kept % | Leading indicator of turnover |
| Solver infeasibility rate by reason | Tells you whether you are capacity-short or constraint-modeling badly |

Track planned cost vs actual cost per assignment. The gap is where your cost model
is wrong, and it is the fastest route to a better objective function.

---

## 13. Technology stack, right-sized

| Layer | Choice | Note |
|---|---|---|
| Core service | Modular monolith — Python (FastAPI) or Java/Spring | Domain modules, not microservices |
| Solver | Separate process, Python + OR-Tools | CPU-bound; isolate so a slow solve can't stall the API |
| Database | PostgreSQL 16 | PostGIS when the fleet warrants it, not on day one |
| Queue | Postgres-backed queue (SKIP LOCKED) or SQS | **Not Kafka.** At this scale it is pure operational overhead |
| Cache | Redis | Distance matrix cache, hot ELD state |
| Dispatcher UI | React + a real map (Mapbox GL / deck.gl) | Must show the plan, the alternatives, and the reasons |
| Driver app | React Native | Or lean on the existing ELD's driver app if it has a workflow module — often better than building one |
| Routing | PC\*MILER or HERE Truck | Plus OSRM self-hosted for cheap estimates |
| Observability | OpenTelemetry + Grafana | Alert on solver latency, infeasibility spikes, ELD sync lag |

The v1 advice to avoid dozens of microservices was correct and is worth repeating.
The thing v1 got backwards was *where* to spend complexity: it over-engineered the
infrastructure (Kafka, service mesh, PostGIS) and under-engineered the decision
logic. Invert that. Your competitive advantage is in the feasibility oracle and the
cost function; everything else should be boring.

---

## 14. If this is a brokerage, not a carrier

Different product. The changes are not cosmetic:

| Dimension | Asset carrier | Brokerage |
|---|---|---|
| Supply | Known drivers, known clocks | Third-party carriers; **you cannot see their HOS** |
| Feasibility | Simulated precisely | Estimated from carrier-reported availability + history |
| Assignment | Dispatch assigns; drivers do not decline | Tender and accept — carriers decline routinely |
| Offer pattern | N/A | **Parallel** offer to a shortlist, first-accept-wins, TTL holds |
| Objective | Cost minimization | Margin = customer rate − carrier buy rate, net of risk |
| Key data | HOS clocks, home time | Carrier scorecard: on-time %, fall-off rate, claims, insurance validity, authority status |
| Key risk | Compliance | **Double-brokering and fraud** — verify authority via FMCSA SAFER, monitor insurance certs |
| Capacity source | Your fleet | Load boards, carrier network, prior lane history |

Sequential waterfall offers are still wrong here. Offer to five carriers at once
with 10-minute TTL holds and a first-accept-wins claim; five sequential declines is
50 minutes of a load sitting cold.

The optimizer structure survives intact — it becomes carrier-to-load matching with
probability-weighted acceptance in the cost function.

---

## 15. Build order

```text
  MVP  ──  Prove the loop, not the scale
  ├── Domain model (driver / tractor / trailer split, stops)
  ├── ELD integration: positions + HOS clocks
  ├── Feasibility oracle with full HOS simulation  ← the hard, valuable part
  ├── Simple cost function (deadhead + driver pay + late risk)
  ├── Min-cost flow over a 12-hour horizon
  ├── dispatch_decisions logging
  └── SHADOW MODE. Change nothing operationally.

  V1   ──  Put it in front of dispatchers
  ├── Dispatcher UI with ranked options + dollar breakdown
  ├── Override capture with reason codes
  ├── Distance matrix caching layer
  ├── Repositioning value (static KMA table)
  ├── Holds + reaper + idempotency
  └── ADVISORY MODE.

  V2   ──  Let it act, narrowly
  ├── Scoped auto-dispatch + kill switch
  ├── Driver app or ELD workflow integration
  ├── Facility dwell model from real arrival data
  ├── Home time and fairness terms
  ├── EDI 204/214/990/210
  └── LLM intake for rate cons and email tenders

  V3   ──  Compound the advantage
  ├── Learned repositioning value function
  ├── Multi-load sequencing / continuous moves (VRPTW)
  ├── Fuel-optimal stop planning
  ├── Backhaul search against load boards
  └── Relay and team-driver network planning
```

---

## 16. The key architectural idea, restated

v1's version:

```text
Load → find nearby trucks → filter eligible → rank by ETA → assign closest
```

v2's version:

```text
Every cycle:
    Project all supply forward (where + when + what clock)
    Project all demand forward (which loads, which windows)
    For each pair: simulate the trip legally end to end
        → infeasible, or a cost in dollars
    Solve for the assignment that minimizes total dollars,
        including the priced option of covering nothing
    Commit atomically, respecting plan stability
    Log every cell of the matrix
```

The shift is from **search** to **optimization**, and from **distance** to
**legally-feasible dollars**. Everything else in this document follows from those
two moves.

---

## 17. Open questions to settle before building

1. **Asset-based or brokerage?** Section 14. This forks nearly everything.
2. **Do drivers have the right to decline?** Determines whether you need an offer
   protocol at all.
3. **What is the real objective** — utilization, on-time service, margin, or driver
   retention? They conflict. The weights encode a business strategy, and the
   business needs to own them, not engineering.
4. **What does a missed load actually cost?** Without `purchased_transport_cost`,
   coverage cannot be priced.
5. **Which ELD?** It is a hard dependency, and switching later is painful.
6. **Is there an incumbent TMS you must coexist with?** Usually yes, and it usually
   owns billing and settlement.
7. **Dedicated lanes or spot?** Dedicated freight has committed capacity that
   should be pinned before the optimizer sees the remaining supply.
8. **Regional, OTR, or both?** Regional runs make HOS the binding constraint and
   home time critical; OTR makes repositioning value dominant.