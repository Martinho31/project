# Decisions log

One entry per parameter, default, addition, or point of disagreement. Updated
as each milestone lands.

## Parameters (build prompt's "ask me, don't assume" table)

No answers were given for any of these, so every default from the build prompt
was taken as-is and is now live in `dispatch/config.py` or the schema:

| Parameter | Value taken | Where it lives |
|---|---|---|
| Asset-based or brokerage | Asset-based | Whole schema assumes owned drivers/tractors; §14 (brokerage) not built |
| Can drivers decline loads? | No — dispatch assigns | No offer/decline state modeled in `assignments.state` beyond the TODO'd OFFERED value |
| Planning horizon | 12 hours | `Settings.planning_horizon_hours` |
| Cycle interval | 60 seconds | `Settings.cycle_interval_seconds` |
| ELD vendor | Stub behind `EldProvider` (Milestone 1) | Not yet built |
| Cost of an uncovered load | `loads.purchased_transport_cost_cents`, else 115% of revenue | `Settings.uncovered_load_cost_fallback_pct_of_revenue`; column is nullable so the fallback has somewhere to apply (Milestone 3/4) |
| Regional or OTR | Mixed | Seed generator draws loads/lanes across the whole Midwest footprint rather than pinning a single operating pattern |
| Home-time hard cutoff | 24 hours past promised | `Settings.home_time_hard_cutoff_hours` |

## Additions beyond architecture §8

- **`facilities` table.** §8 has `stops.facility_id` and
  `facility_dwell_stats.facility_id` but never defines the table those
  foreign keys point at. Added a minimal `facilities(id, name, lat, lon)` —
  enough to seed realistic shipper/receiver identities and support the dwell
  model in Milestone 3. Not a design disagreement, just a gap that has to be
  filled for the schema to be creatable at all.
- **CHECK constraints on every enum-like column.** The doc doesn't specify
  storage for fields like `status`, `stop_type`, `infeasibility_reason`, etc.
  Chose `VARCHAR + CHECK` (`native_enum=False` in SQLAlchemy) over native
  Postgres `ENUM` types: adding a new `infeasibility_reason` later is an
  `ALTER TABLE ... DROP CONSTRAINT / ADD CONSTRAINT`, not the more invasive
  `ALTER TYPE ... ADD VALUE` (which can't run inside a transaction on older
  Postgres and can't be removed at all). Given `dispatch_decisions` is
  explicitly the place we expect to keep discovering new infeasibility
  reasons during the shadow-mode phase (architecture §12), optimizing for
  "cheap to extend" over "DB-enforced enum" seemed right.
- **`positions` left unpartitioned for now.** §8 calls for
  `PARTITION BY RANGE (recorded_at)`. At 50–150 units this table won't be
  large enough to need it yet, and the anti-goals section explicitly warns
  against over-engineering infrastructure ahead of the decision logic.
  Left a `TODO(scale)` comment in `dispatch/db/models/telemetry.py`.

## No disagreements with the architecture doc at Milestone 0

Milestone 0 is schema-only; nothing here contradicts §3 or §8.

## Milestone 1 (HOS engine) decisions

- **HOS cycle: 70 hours / 8 days, as a global config default** (user's
  explicit choice, not assumed) — `HosClock.cycle_limit_seconds` defaults to
  `70*3600` but is overridable per-instance if a future fleet needs 60/7.
- **Cost accumulation moved out of `simulate_trip`**, deviating from
  architecture §4.2's pseudocode, which computes dollar cost inline. Flagged
  during design review, no objection raised. `simulate_trip` returns a
  factual ledger (`Feasible.events`) instead; Milestone 3 prices it. See
  `docs/hos-design-notes.md` for the full rationale.
- **Sleeper-berth splits scoped to exactly 8/2 and 7/3**, applied atomically
  via `HosClock.apply_sleeper_split_pair()`, never auto-elected by the
  rest-inserter. Not the fully generalized reading of 49 CFR 395.1(g) — see
  design notes.
- **Team-driver handoff modeled as instantaneous** (no changeover time). A
  known MVP simplification, not hidden.
- **`DutyStatus`, `SleeperSplitState`, `AppointmentType`, and
  `InfeasibilityReason` moved from `dispatch/db/models/enums.py` to
  `dispatch/hos/types.py`** (a refactor during Milestone 1, existing tests
  re-verified green after). Reason: importing any name from
  `dispatch.db.models.enums` transitively executes
  `dispatch/db/models/__init__.py`, which imports every SQLAlchemy model —
  meaning the HOS engine would have depended on SQLAlchemy just to get an
  enum. The DB layer now imports and re-exports these four from the domain
  layer instead of redefining them.
- **Outstanding, not skipped:** the build prompt's FMCSA ETHOS
  cross-validation (~30 scenarios run through `eld.fmcsa.dot.gov/HOSRuleTool`,
  committed as fixtures) has not been done — it requires a human (or a
  browser-capable session) to actually operate that external tool. The
  golden suite covers the same scenarios structurally in the meantime.

## Milestone 2 (routing adapter) decisions

- **Single TTL instead of architecture §9's two (7d distance / 15min time).**
  Neither `RouteProvider` implementation here returns traffic-adjusted time
  from a source cheaper to refresh than the full route computation — Valhalla
  truck costing isn't traffic-aware, and the stub is static. Splitting the
  TTL wouldn't save an API call yet, so `CachedRouteProvider` uses one TTL
  for the whole `(miles, drive_seconds)` pair (default 7 days). Revisit if a
  traffic-aware time source is added later.
- **Cache bucketing key is `(h3_cell_from, h3_cell_to, equipment_type)`**,
  where `equipment_type` is the coarse category on `TruckProfile` (e.g.
  `DRY_VAN`), not exact dimensions. Matches architecture §9's
  `(h3_from, h3_to, equipment_class)` literally; exact per-trailer height/
  weight variance is treated as noise at this fleet's scale.
- **No live Valhalla integration test.** Standing up a real Valhalla instance
  needs routing tiles built from an OSM extract — an operational task, not
  something this milestone's test suite can exercise (and the gate requires
  the suite to run with no network). `ValhallaRouteProvider`'s request
  construction (unit conversion to meters/metric tons, hazmat flag) and
  response parsing (including unreachable-cell → `None`) are tested against
  `httpx.MockTransport` instead. `docker-compose.yml` has the service
  definition ready for when a tile source is available.
- **Batch-miss fetching uses the unique set of missing origins × missing
  destinations**, not a sparse pairwise call — this matches how Valhalla's
  `/sources_to_targets` API actually shapes a request (it's inherently a
  full matrix, not a pairwise endpoint) and opportunistically caches every
  cell in that sub-matrix, not just the ones originally requested.

## Milestone 3 (cost model) decisions

- **`DriverPayType` moved to `dispatch/cost/types.py`**, same pattern as
  Milestone 1's HOS enums — `dispatch/db/models/enums.py` imports and
  re-exports it so the cost model never imports SQLAlchemy transitively.
- **`explain_cost(breakdown, label)` instead of the literal
  `explain_cost(truck, load)` signature the build prompt names.** Pricing a
  real (truck, load) pair needs the *output* of Milestone 1 (a simulated
  trip's event ledger) and Milestone 2 (routing miles) — assembling those
  from raw ORM rows is Milestone 4's job (the dispatch cycle), not the cost
  model's. `compute_cost_breakdown`/`explain_cost` take the already-assembled
  `TripPricingInput` bundle instead; Milestone 4 will build one of these from
  a real `PowerUnit`/`Load` pair and call this.
- **`compute_cost_breakdown` takes `home_time_hard_cutoff_hours` as an
  explicit parameter** (default 24, matching `Settings.home_time_hard_cutoff_hours`)
  rather than importing global settings — keeps the cost model pure and
  testable without env-var coupling; Milestone 4 passes the configured value
  through.
- **Team driver pay policy**: PER_MILE and PERCENTAGE pay each crew member
  based on the *whole* trip's miles/revenue (reflecting that a team costs
  two drivers' pay for one truck); HOURLY pays each driver only for *their
  own* driving time from the HOS ledger. This is a genuine business-policy
  choice that varies by carrier, not something the architecture doc specifies
  for team ops — flagged here rather than assumed silently.
- **`service_failure_cost_cents` is a deterministic flat penalty**
  (`will_miss_preferred_window: bool` × a flat cents value), not a real
  `P(failure) × penalty` probability estimate. There's no historical on-time
  data yet to fit a probability from — same situation as detention's stub,
  just not named "stub" in the build prompt's term list. Revisit once
  `facility_dwell_stats`/on-time tracking has real data.
- **A mandatory 30-minute break is priced at $0** in `rest_cost_cents` — it's
  already reflected in hourly driver pay, and has no marginal cost for
  per-mile drivers. Only `RESET_10HR` and `RESTART_34HR` get a dollar line.

## Bug found and fixed during Milestone 4

Testing `build_demand` against SQLite surfaced a real schema-drift bug, not
just a SQLite quirk: every ORM model used bare `Mapped[datetime]` /
`Mapped[datetime | None]` annotations, and SQLAlchemy 2.0's automatic type
inference for those defaults to `DateTime(timezone=False)` — silently
disagreeing with the hand-written Alembic migration (0001), which explicitly
declares `DateTime(timezone=True)` on every timestamp column. Postgres itself
was never affected (the migration's raw DDL is what actually runs), but
`Base.metadata.create_all()` — used as a safety-net in the seed script — would
have created naive `timestamp` columns instead of `timestamptz`, a real
divergence risk. Fixed at the root: `Base.type_annotation_map = {datetime:
DateTime(timezone=True)}` in `dispatch/db/base.py`, so every `Mapped[datetime]`
field is timezone-aware by construction, matching the migration everywhere,
without touching 16 individual column declarations.

## Milestone 4 performance gate: NOT MET, reported honestly

**Gate:** solver latency under 2 seconds at 150 units x 500 loads. **Actual,
after optimization: p50 = 6.1s, p99 = 6.4s (sequential).** This is a real
miss, not a rounding error, and it's reported here rather than glossed over.

**What was tried:**
1. Memoized h3 cell computation (`dispatch/routing/cache.py`) — many pairs
   share exact coordinates. Modest win (~13%).
2. Replaced `dataclasses.replace()` with direct `HosClock(...)` construction
   in `advance()` — profiling showed `replace()`'s generic field-introspection
   was over a third of total time. Real win.
3. Precompute each load's internal (non-deadhead) legs once per load instead
   of once per (truck, load) pair (`build_internal_trip_stops`) — real but
   modest win, since most seeded loads are 2-stop (only one leg to dedupe).
4. `slots=True` on every hot dataclass (`HosClock`, `TripStop`, `TripLegEvent`,
   etc.) — negligible measured effect.
5. **Multiprocessing the pair-evaluation loop — made it WORSE (7-9s), not
   better**, and was reverted (code kept as `dispatch/solver/parallel.py`,
   defaulting to sequential). Root cause: `ProcessPoolExecutor` on Windows
   uses `spawn`, which re-imports the whole process and re-pickles shared
   state (500 loads' worth of nested stop data, a growing route cache) on
   every dispatch; at 4 cores and this payload size, that overhead exceeded
   the parallelism benefit even after moving shared data into a pool
   `initializer` to avoid re-pickling it per task.

**Root cause of the remaining gap:** the synthetic seed data
(`dispatch/seed/midwest.py`) packs all 33 facility cities into one compact
Midwest cluster (a ~900-mile span). Architecture §9's own performance
argument — "haversine prefilter... kills ~95%" — assumes a realistically
dispersed freight network where most truck/load pairs are obviously
geographically irrelevant before any routing or HOS work runs. This seed
data doesn't have that property: nearly every one of the 75,000 pairs looks
geographically plausible, so the full weight of HOS simulation lands on
~40,000+ pairs instead of the ~5% the architecture's own numbers assume. This
makes the benchmark closer to a pathological worst case than a realistic one.

**Why I didn't add a hard geographic cutoff to close the gap:** it would
have been the fastest fix, but a hard "too far, skip HOS simulation" rule at
the feasibility layer is exactly the `filterByDriverAvailability()`-style
shortcut invariant 1 rules out, and risks the same class of bug as the
required "projected availability" test (a truck's *current* distance can be
irrelevant if it's projected to be much closer by pickup time). Architecture
§9's haversine prefilter is scoped to the routing/matrix layer (skip an
expensive distance-matrix API call for absurd pairs) — I kept it there
(`CachedRouteProvider`) rather than promoting it to a feasibility filter.

**Recommended follow-ups, not implemented here:**
- Seed a more geographically realistic (dispersed) synthetic footprint and
  re-measure — the current one may be understating how much the architecture's
  own assumptions already solve this.
- A documented, principled candidate-shortlist (e.g., K geographically-nearest
  trucks per load, using *projected* not current location) instead of a full
  cross product — standard practice in large-scale assignment systems, but
  needs care to not reintroduce the greedy-failure/projected-availability
  bugs this build specifically guards against.
- Move the hot HOS-simulation loop to a compiled extension if pure Python
  can't close the remaining gap even with realistic geographic sparsity.

**User decision (explicit):** proceed to Milestone 5 with this gap open and
documented, rather than spend further time on it now. Revisit once real
usage data shows whether it matters at the fleet's actual geographic spread.

## Milestone 4 (solver and dispatch cycle) decisions

- **Min-cost flow uses a "baseline minus discount" reformulation**, not the
  literal phantom-truck/phantom-load padding architecture §6.1's matrix
  diagram suggests. Every load's uncovered cost is paid by default (the
  baseline, a constant); each feasible arc's cost is `pair_cost -
  uncovered_cost` (can be negative). Minimizing total flow cost is
  algebraically equivalent to minimizing `baseline + sum(chosen arcs)`, needs
  no phantom nodes, and OR-Tools handles the negative arc costs natively
  since the graph is a strict DAG (source → supply → demand → sink, or
  supply → sink directly — no cycles possible). Verified by hand against the
  required greedy-failure case before writing any code; the test passed on
  the first try. See `solver/matching.py`'s docstring.
- **Added `InfeasibilityReason.NO_ROUTE`** for the (currently untested-in-
  practice, since `StubRouteProvider` never returns it) case where a
  `RouteProvider` reports no route exists between two points.
- **Added `dispatch_decisions.deadhead_miles` / `.loaded_miles`** (float,
  nullable) — needed for Milestone 5's empty-mile metric, which can't be
  derived from `cost_breakdown` without breaking invariant 5 (breakdown
  values must sum exactly to `cost_cents`; miles aren't a cost term).
  Populated in `PairEvaluation` → `evaluate_pair` → `cycle.py`.
- **`build_supply`'s HOS clock is read as-is from `hos_clocks`**, not
  dead-reckoned forward from `as_of` to `now` — architecture §4.3 describes
  that machinery as a real production concern; out of scope for this MVP
  milestone (see `supply.py`'s docstring).
- **`build_demand` filters on `window_start <= horizon_end` only** — it does
  not exclude loads whose pickup window has already passed. Combined with
  nothing updating `Load.status` after a TENTATIVE assignment (a deliberate
  scope boundary — this MVP is read-only w.r.t. operations, invariant 7),
  this means loads accumulate as "still NEW" across replayed days rather
  than dropping out once considered. This surfaced concretely in Milestone
  5's replay demo (see below) — not fixed here, flagged as a real follow-up.

## Milestone 5 (shadow mode) decisions and findings

- **Reporting metrics implemented as plain query functions**
  (`shadow/metrics.py`), not literal SQL `VIEW` objects — same information,
  no extra migration, easier to unit test. Revisit as real DB views if a BI
  tool needs to query them directly later.
- **Replay defaults to 1 cycle/day**, not a full 60-second-interval
  simulation of every cycle that would have run live — `replay_day`/
  `replay_week` take `cycles_per_day` as a parameter for finer granularity,
  but the gate ("replay a seeded week") doesn't require replaying every
  60-second tick, and doing so for a synthetic week would mean ~10,080
  cycles, not a meaningful use of compute for a demo.
- **The overrides CSV ingest was demonstrated with synthetically generated
  overrides** (`scripts/shadow_replay_demo.py` fabricates a handful,
  pointing at a real alternative feasible unit from the same run), since a
  freshly seeded synthetic week has no real historical dispatcher decisions
  to import. The ingest path and disagreement report logic are exercised
  for real; only the input data is synthetic, which is exactly what the
  ingest path is *for* once real dispatcher data exists.
- **Real finding from running the gate demo, not swept under the rug**:
  coverage rate came out low (6.2% on day 1, declining to 3.2% by day 7) and
  `EQUIPMENT_MISMATCH` (~41%) / `MISSED_APPOINTMENT` (~29%) dominate the
  infeasibility breakdown. The declining coverage is a direct consequence of
  the `build_demand` gap noted above (loads pile up across days rather than
  clearing), not a solver defect — worth fixing before this could inform a
  real rollout decision, but the *mechanism* (the infeasibility-by-reason
  breakdown telling you something concrete) worked exactly as architecture
  §12 says it should: a 41% `EQUIPMENT_MISMATCH` rate is a real, actionable
  signal about the seeded fleet's dry-van/reefer mix vs. demand mix.

## Environment notes (not design decisions, but worth recording)

- This machine had neither Python nor Docker installed. Installed
  **Python 3.12.10** and (attempted) **Docker Desktop** via `winget`, with
  explicit user sign-off first.
- Windows ships 0-byte "app execution alias" stubs for `python.exe` /
  `python3.exe` that shadow a real install on PATH and just print a Microsoft
  Store prompt. Removed them (`%LOCALAPPDATA%\Microsoft\WindowsApps\python*.exe`)
  so the real interpreter resolves first. Reversible, no data was at risk —
  they're 0-byte stubs, not the real binaries.
- **Docker Desktop's installer failed non-interactively** — it requires an
  interactive UAC elevation prompt that an unattended `winget install` can't
  satisfy (`exit code 4294967291`). `docker compose up` will not work until
  a human completes that install (re-run
  `winget install --id Docker.DockerDesktop -e` from an interactive admin
  session, or download/run the installer directly).
- To keep building and actually verify migrations/seeding against real
  Postgres semantics (ARRAY, JSONB, CHECK constraints) rather than only
  SQLite, `scripts/devdb.py` runs a real embedded PostgreSQL 16 via the
  `pgserver` PyPI package — a plain user process, no admin, no Docker. It's
  a local-only fallback, not part of the shipped stack; see the script's
  docstring. All Milestone 0 verification (migration up/down, seed script,
  row-count/distribution checks) in this log ran against it.
- Installed GNU Make (`ezwinports.make` via winget) since Windows has no
  native `make`, so the `Makefile` in the Definition of Done actually runs
  here.

## Database platform: Supabase (2026-08-23)

Switched the project's Postgres from a locally-run instance
(docker-compose's `postgres` service, or `scripts/devdb.py`'s embedded
fallback) to a hosted **Supabase** Postgres project, per explicit user
request alongside the multi-tenancy scope pivot (see the section above).
Rationale and what changed:

- Nothing in the schema or ORM layer is Supabase-specific — it's vanilla
  Postgres underneath (ARRAY, JSONB, CHECK constraints all supported), so
  this was a connection-string change, not a schema or code change.
  `DATABASE_URL` now points at Supabase's **Session pooler** endpoint (port
  5432 via `*.pooler.supabase.com`) rather than Transaction pooler (port
  6543 — pgbouncer transaction mode, which doesn't reliably support the
  session-level behavior Alembic's DDL relies on) or the raw Direct
  connection (IPv6-only, which most networks including this one can't reach
  without an add-on).
- `docker-compose.yml`'s `postgres` service was removed entirely (Valhalla's
  service is unaffected — Supabase has no routing-tile equivalent).
- `scripts/devdb.py` (the embedded, no-Docker, no-admin Postgres fallback
  built earlier in this project for a machine that couldn't complete a
  Docker Desktop install) is kept, but demoted from "primary local dev path"
  to "fully-offline fallback only" — normal development now targets the
  hosted Supabase project.
- Real credentials live only in each developer's local `.env` (gitignored);
  `example.env` documents the expected URI shape with placeholders, not a
  real connection string.
- Noted as relevant to a **future** sub-project, not acted on now: Supabase
  also offers managed Auth, which could substantially reduce the scope of
  the accounts/auth sub-project on the SaaS roadmap (see the multi-tenancy
  section above for the full list of deferred sub-projects). Not decided or
  built — just worth remembering when that sub-project is scoped.

## Multi-tenancy: single-tenant internal tool -> multi-tenant SaaS foundation (2026-08-23)

The user clarified the actual goal for this project: a SaaS product sold to
multiple trucking companies, not an internal tool for one carrier. This is a
real scope pivot from the build prompt's original framing (`docs/dispatch-architecture-v2.md`
scoped a single-tenant system), not a continuation of it. Full design in
`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`; summary of what
was decided and built:

- **Isolation model: shared tables + `organization_id` column**, not
  schema-per-tenant or database-per-tenant — the standard, cheapest-to-operate
  approach for early-stage B2B SaaS, chosen explicitly since there's no known
  compliance requirement forcing heavier isolation yet.
- **Every tenant-owned table** (drivers, tractors, trailers, power_units,
  facilities, loads, stops, load_requirements, assignments, assignment_stops,
  dispatch_runs, dispatch_decisions, dispatcher_overrides,
  facility_dwell_stats, positions, hos_clocks) got a required
  `organization_id` FK, indexed. `hos_clocks` carries it directly
  (denormalized from `drivers.organization_id`) since `solver/supply.py`
  queries it heavily. `market_values` is the one table that stays global —
  KMA-based market pricing is industry data, not carrier-specific.
- **Previously globally-unique columns became unique per tenant**:
  `drivers.cdl_number`, `tractors.unit_number`, `trailers.unit_number`,
  `loads.reference_number`. Two organizations seeded with the same
  deterministic `rng_seed` now produce identical CDL/unit numbers without
  colliding — exercised directly in `tests/seed/test_generate.py`.
- **No ambient/thread-local "current tenant."** Every DB-touching function
  gained an explicit `organization_id: int` parameter, always the second
  positional argument right after `session` — matches how this codebase
  already threads `now`, `weights`, and `route_provider` explicitly, and is a
  deliberate defense against the exact class of bug (a forgotten ambient
  context) that causes cross-tenant data leaks.
- **Migration `0001` was edited in place**, not stacked, consistent with
  every prior schema change in this project (still pre-release, no real data
  to preserve). It declares `organization_id NOT NULL` directly on every
  `create_table` call rather than backfilling nullable columns, since the
  established post-edit workflow (`alembic downgrade base && alembic upgrade
  head`, then reseed) never runs against live data anyway.
- **Two open questions from the spec were resolved before implementation**
  (asked of the user directly, not guessed):
  - `run_forever` iterates all organizations in one process, sequentially,
    one dispatch cycle per tenant per tick — `shadow/runner.py`'s
    `run_one_tick`. Per-tenant runner processes were considered and
    explicitly deferred. A tenant whose cycle raises is logged and skipped,
    not allowed to abort the rest of the tick.
  - `CostWeights` stays global, not per-tenant, for now — YAGNI until a
    second real tenant needs different weights.
- **Cross-tenant-leak tests exist for every DB-touching function that changed**
  (`build_supply`, `build_demand`, `run_dispatch_cycle`, `replay_day`,
  `build_disagreement_report`, the shadow metrics functions, `run_one_tick`),
  each proving one organization's query never returns another's rows — not
  just that the new column round-trips.
- **Known accepted simplification, not a defect**: `facilities` (and
  therefore `facility_dwell_stats`) are tenant-scoped, so two carriers
  serving the same physical shipper each get their own `facilities` row —
  no cross-tenant facility/dwell-stats sharing even though the underlying
  physical dwell time is genuinely shared. Revisit if dwell-stats accuracy
  across tenants ever matters.
- **Explicitly out of scope for this sub-project** (each needs its own
  brainstorming pass later, per the spec): dispatcher-facing UI,
  accounts/auth, customer onboarding/data ingestion, billing,
  signup/marketing.

## Dispatcher UI (live agent + override UI)

Second of the six SaaS sub-projects identified in the multi-tenancy pivot
above (dispatcher UI). Full design in
`docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md`, implemented per
`docs/superpowers/plans/2026-08-29-dispatcher-ui-implementation.md` (19
tasks, all complete — see `HANDOVER.md`'s UPDATE 5 for the final status).
Summary of what was decided and built:

- **Product framing: an agentic dispatcher, not a review UI.** The solver's
  output *is* the operational plan — new loads get assigned to a driver
  automatically, live, using the existing cost-based solver
  (`run_dispatch_cycle`, unchanged). A person's role shifts from doing the
  dispatching to overseeing it: watching live assignments and overriding any
  that look wrong. This is a materially different product than "a UI for
  reviewing solver suggestions."
- **Assignment lifecycle: TENTATIVE → COMMITTED → (optionally) SUPERSEDED**,
  all on the existing `assignments` table. `run_dispatch_cycle` already
  writes a `TENTATIVE` Assignment per chosen pair (unchanged Milestone 4
  behavior); the new live wrapper (`dispatch.live.commit`) transitions each
  to `COMMITTED` (`created_by='SOLVER'`, `committed_at=now`) and flips the
  Load to `status=COVERED`. A human override (`dispatch.live.override`)
  writes a *new* `Assignment` row (`state=COMMITTED`,
  `created_by='DISPATCHER:{user_id}'`) for the chosen alternative and
  transitions the agent's prior Assignment for that load to a new
  `SUPERSEDED` state — distinct from `CANCELLED`, which means the load
  itself was cancelled, not reassigned. Uncovered loads get no Assignment at
  all; they stay `status=NEW` and surface as an exception until the next
  trigger (new load event or backlog sweep) resolves them.
- **Correction made during planning: reused `assignments`, not new
  `dispatch_decisions` columns.** The spec's own header records this as a
  correction from an earlier draft. `dispatch_decisions` stays exactly what
  it already was — the solver's evaluated-pairs audit log (`feasible`,
  `cost_cents`, reason) — queried read-only by the UI to build the override
  panel's ranked-alternatives list and reasoning display, but never written
  to from the UI. Reusing `assignments`' own existing state machine
  (`created_by`, `committed_at` already existed for exactly this purpose)
  avoided adding a parallel, redundant set of columns to a table whose job
  was already well-defined and tested. The only additions were
  `assignments.state = 'SUPERSEDED'` (a data-level enum value, not a schema
  migration — per `enums.py`'s existing `native_enum=False` pattern) and
  `assignments.override_reason TEXT` (new, nullable — the override panel's
  free-text reason field had nowhere else to live).
- **Two-Vercel-project architecture.** `api/` (three Python Vercel
  Functions — `dispatch_agent.py` the new-load webhook, `dispatch_sweep.py`
  the Cron backlog sweep, `dispatch_override.py` the JWT-gated human-override
  write endpoint) and `web/` (the Next.js dispatcher-facing app) are deployed
  as two separate Vercel projects, not one. Both are thin entrypoints around
  the existing `dispatch` package (`run_dispatch_cycle`, `build_supply`,
  `build_demand` — the same functions `shadow/runner.py` already calls) and
  Supabase Postgres is the only thing they share, via direct DB access plus
  Supabase Realtime for the UI's live updates (no polling, no new backend
  API layer between them). Chosen to match the stack (Next.js + Vercel,
  direct Supabase, no new persistent worker process to host/monitor) and to
  keep the tested Milestone 3/4 solver logic as the single source of truth
  for assignment decisions — the Vercel Functions import `dispatch` directly
  rather than reimplementing any of it behind an API.
- **Backlog-sweep design for the driver-availability gap.** A driver
  becoming available (finishing a load, coming back from a break) is not a
  DB event with an obvious trigger the way a new `loads` INSERT is; building
  one would mean new event-driven infrastructure for a genuinely rare-ish
  case. v1 resolves this with a low-frequency, narrowly-scoped alternative
  instead: a Vercel Cron job (`api/dispatch_sweep.py`, `dispatch.live.sweep`)
  re-runs `run_dispatch_cycle` only for organizations with at least one
  outstanding "no feasible driver" exception — not a full sweep of every
  organization, just retrying the current backlog — using the same
  dispatch-agent code path as the webhook trigger. Explicitly deferred (per
  the spec's non-goals): true event-driven triggering for "driver becomes
  available" as a new DB event; that remains future work if the sweep's
  latency ever proves too coarse.
- **Recurring cross-tenant-test-coincidental-pass pattern (5 instances, all
  fixed) — a real lesson about this codebase's tests, not just this
  sub-project's.** Across Tasks 4, 6, 7, 9, and 8 (the last two caught
  proactively by the implementer before review), a newly-written
  cross-tenant/scoping test initially passed for the wrong reason: some
  *other* globally-unique field in the test data (a primary key, a `run_id`,
  or simply "the other org has zero rows of any kind") happened to
  disambiguate the result even with the actual `organization_id` filter
  deleted from the code under test. The test read as proving tenant
  isolation but was structurally incapable of catching a broken filter. The
  fix pattern each time was the same: reuse the *same* real row identifiers
  (load id, run id, PK) across both organizations in the test, so only the
  `organization_id` argument differs — that's the only way a passing
  assertion actually proves the filter is load-bearing. The generalizable
  question, worth asking of every future cross-tenant test in this
  codebase: "would this test still pass if the relevant `organization_id`
  check were deleted from the code?" — if yes, the test isn't proving what
  its name claims, no matter how many rows or assertions it has. Full
  per-task detail lives in the (worktree-local, git-ignored) SDD ledger,
  `.superpowers/sdd/2026-08-29-dispatcher-ui-implementation/progress.md`.
- **Explicitly out of scope / deferred, matching the spec's non-goals**:
  full accounts/auth (invites, role management, billing tie-in) — only
  enough Supabase-Auth login to gate the UI per-organization was built; a
  driver-facing app/portal (drivers get an email, not a screen); SMS
  notifications (email only, via Resend); true event-driven "driver becomes
  available" triggering (see backlog-sweep above); and the other four SaaS
  sub-projects from the multi-tenancy pivot (accounts/auth, customer
  onboarding/data ingestion, billing, signup/marketing) — each still needs
  its own `superpowers:brainstorming` pass.
