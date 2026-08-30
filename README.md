# Truck Dispatch Optimizer — Shadow-Mode MVP

Decision core for an asset-based carrier's dispatch: a batch min-cost solver over
a legally-simulated HOS feasibility oracle, run in shadow mode alongside human
dispatchers. See `docs/dispatch-architecture-v2.md` for the full design and
`docs/DECISIONS.md` for every parameter choice, default, and place this build
diverges from or extends that document.

Built milestone by milestone per the build prompt; each milestone stops at a
gate for review. Current status: **Milestone 0 (skeleton + domain model) complete.**

## Setup

Database: a hosted [Supabase](https://supabase.com) Postgres project, not a
local/Dockerized Postgres. Create a free project at
supabase.com/dashboard, then from **Project Settings → Database →
Connection string** copy the **Session pooler** URI (not the Transaction
pooler on port 6543 — that mode doesn't support the session-level features
Alembic's DDL needs; not the raw Direct connection either, since that's
IPv6-only and most networks are IPv4-only).

```
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS/Linux
pip install -e ".[dev]"

cp example.env .env             # then paste your Supabase connection string into DATABASE_URL
alembic upgrade head
python -m dispatch.seed.generate --days 1 --loads-per-day 150

pytest -q                       # or: make test
```

`docker-compose.yml` no longer runs Postgres — only Valhalla (routing), which
has no Supabase equivalent. See `example.env` for the exact `DATABASE_URL`
format expected.

### Fully-offline fallback (no network / no Supabase project)

`scripts/devdb.py` runs a real embedded PostgreSQL as a plain user process
(via the `pgserver` PyPI package) — no admin rights, no Docker, no network.
It predates the move to Supabase (originally a workaround for this machine's
failed Docker Desktop install) and is kept as a fallback for fully offline
work only — normal development should use the hosted Supabase project above.
Usage:

```
python scripts/devdb.py .devdb
# prints DEVDB_URI=postgresql://... — export it as DATABASE_URL and proceed as above
```

## Project layout

```
src/dispatch/
  config.py           settings (env-driven, one place for every tunable)
  db/
    base.py            SQLAlchemy engine/session/Base
    models/            one module per domain area (tenancy, assets, hos, loads, assignments, audit, reference, telemetry)
  seed/
    midwest.py          synthetic Midwest city/KMA footprint
    generate.py          deterministic fleet + load generator
alembic/                migrations (0001 = full Milestone 0 schema)
tests/                  model round-trip tests (Milestone 1+ adds the HOS golden suite, solver tests, etc.)
docs/
  dispatch-architecture-v2.md   the spec
  erd.md                        entity-relationship diagram
  DECISIONS.md                  parameter choices, assumed defaults, and disagreements
```

## Cost model (Milestone 3)

`dispatch/cost/` prices a trip Milestones 1 (HOS) and 2 (routing) already
simulated — it never calls `simulate_trip` or a `RouteProvider` itself. Eight
terms (architecture §5), each a small pure function in `model.py`, assembled
by `compute_cost_breakdown()` into a dict whose values sum exactly to the
total (no floats for money, ever — invariant 5). Every dollar-weight lives in
`config.py`'s `CostWeights`, each with a comment on the business question it
encodes, so a non-engineer can find and argue about them without reading
code. `explain_cost(breakdown, label)` prints (and returns) a readable dollar
breakdown; run `python scripts/cost_explain_demo.py` to see one.

## Solver and dispatch cycle (Milestone 4)

`dispatch/solver/` is the whole loop from architecture §2: `supply.py` +
`demand.py` (DB-touching builders), `feasibility.py` (`evaluate_pair` — wires
HOS simulation + routing + cost pricing together for one pair; structural
checks like equipment/endorsement/team run first and never touch HOS or
routing), `matching.py` (`solve_assignment` — the min-cost flow, with "leave
uncovered" and "leave idle" as real priced options), and `cycle.py`
(`run_dispatch_cycle` — orchestrates all of it and persists to
`dispatch_runs`/`dispatch_decisions`/TENTATIVE `assignments`).

**Known gap:** the 150-units-x-500-loads-under-2-seconds latency gate is not
met (measured p50 ≈ 6.1s). Full writeup, what was tried, and why, is in
`docs/DECISIONS.md` — not hidden. `python scripts/solver_latency_benchmark.py`
reproduces the measurement (seed 150 units / 500 loads first).

## Shadow mode (Milestone 5)

`dispatch/shadow/` runs the loop for real: `runner.py` (`run_forever` — the
scheduled 60-second loop), `replay.py` (`replay_day`/`replay_week` — rerun
the cycle over historical dates already in the DB), `overrides.py` (CSV
ingest for dispatcher overrides), `report.py` (`build_disagreement_report` —
the highest-value output per architecture §12: solver's pick vs. human's
pick, dollar delta, and the solver's stated reason), and `metrics.py`
(coverage rate, infeasibility rate by reason, projected empty-mile %, solver
latency).

Run the gate demo (seeds a week with the default 60-unit fleet, replays it,
fabricates a few synthetic overrides since a fresh seed has no real
dispatcher history, and prints the disagreement report):

```
make shadow-replay
```

**Real finding from running it**, not hidden: coverage rate comes out low
and declines across the replayed week (6.2% → 3.2%). This traces to a genuine
gap, not a solver defect — `build_demand` never excludes a load once its
pickup window has passed, and nothing marks `Load.status` covered after a
TENTATIVE assignment (in scope for a later milestone), so the same loads
pile up as "still NEW" every cycle. The infeasibility-by-reason breakdown
worked exactly as architecture §12 predicts, though: `EQUIPMENT_MISMATCH`
at ~41% is a real, actionable signal about the seeded fleet's dry-van/reefer
mix. Full detail in `docs/DECISIONS.md`.

## Dispatcher UI

After `alembic upgrade head`, apply the Supabase-specific profiles/RLS
script once per environment (not covered by Alembic — see
`supabase/sql/002_profiles_and_rls.sql`'s header comment for why):

```bash
psql "$DATABASE_URL" -f supabase/sql/002_profiles_and_rls.sql
```

New users need a `profiles` row created (linking their Supabase Auth user
id to an `organization_id`) before they can see any data — there's no
self-service signup in v1 (see the spec's non-goals); insert this manually
for now:

```sql
insert into public.profiles (id, organization_id) values ('<auth-user-uuid>', <organization_id>);
```

### Manual verification

The automated suite (`pytest`, Vitest) covers unit- and integration-level
behavior, but there's no automated end-to-end test against a real Supabase +
Vercel deployment — the equivalent of the shadow-mode gate demo every prior
milestone got. Once both Vercel projects (`api/` and `web/`) are deployed
with their env vars and the SQL scripts above are applied, verify the full
live loop by hand:

1. **Insert a real load** against the real Supabase project (either via the
   app that originates loads, or a direct `insert into loads (...)`) for an
   organization that has at least one available driver.
2. **Confirm the webhook fires `api/dispatch_agent.py`** — check the
   Vercel Function's logs for the invocation, and confirm a new
   `dispatch_runs` row appears with `trigger_reason='new_load'`.
3. **Confirm an email arrives** at the assigned driver's `drivers.email`
   address (via Resend) with the load details.
4. **Confirm the dashboard reflects the assignment live**, with no manual
   refresh — the `web/` app's live feed is Supabase-Realtime-driven, so the
   new `COMMITTED` Assignment should appear within a second or two of the
   webhook completing.

If a load has no feasible driver, confirm instead that it surfaces in the
"Needs you" exceptions panel rather than silently disappearing, and that it
clears once the backlog sweep (or a new trigger) resolves it.

## Swapping providers later

- **ELD**: `EldProvider` interface (Milestone 1) will wrap HOS clock + position
  reads. The MVP ships a stub that reads/writes `hos_clocks` directly; a real
  integration (Samsara, Motive, Omnitracs) implements the same interface and
  is a config change, not a rewrite.
- **Routing**: `RouteProvider` interface (`dispatch/routing/provider.py`) has
  `ValhallaRouteProvider` (Docker, truck costing, `/sources_to_targets` matrix
  endpoint) and `StubRouteProvider` (haversine × 1.25 at a fixed speed —
  what every offline test runs against). `CachedRouteProvider` wraps either
  one with the four-layer cache from architecture §9 (haversine prefilter →
  H3-cell lookup → one batch call for misses); run
  `python scripts/routing_cache_demo.py` to see the hit rate warm up across
  simulated dispatch cycles. **Valhalla mileage is for planning only** —
  carriers bill on PC\*MILER practical miles, and this codebase never assumes
  the two are the same number; picking a billing mileage source of truth is a
  separate, later decision. Standing up a real Valhalla instance requires
  building routing tiles from an OSM extract (see `docker-compose.yml`) —
  that's an operational step outside this milestone's automated tests, which
  exercise `ValhallaRouteProvider`'s request/response handling against a
  mocked HTTP transport instead.

## Non-negotiable invariants

See the build prompt / `docs/DECISIONS.md` for the full list. The two that
would need the strongest argument to change: HOS is *simulated*, never
filtered by a boolean; and assignment is *batch* (min-cost flow), never a
greedy per-load loop.
