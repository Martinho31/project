# Multi-tenancy design

**Status:** Approved by user in chat (2026-08-23), then approved as a
written document (2026-08-23), including resolution of the two open
questions on runner architecture and `CostWeights` scope (see Open
Questions below). Next step: `writing-plans` to produce an implementation
plan.

## Context

The build prompt this project was built from (`docs/dispatch-architecture-v2.md`,
`docs/DECISIONS.md`) scoped a **single-tenant, internal** decision engine for
one asset-based carrier's own dispatch operation. All five of that build
prompt's milestones are complete (schema, HOS engine, routing, cost model,
solver/dispatch cycle, shadow mode) — see `docs/DECISIONS.md` for the full
history and `HANDOVER.md` for environment/operational notes.

The user has since clarified the actual goal: **this is going to be a SaaS
product sold to other trucking companies**, not an internal tool for one
carrier. That changes a foundational assumption baked into every table in the
schema: there is currently no notion of "which customer does this row belong
to." Multi-tenancy was chosen (via `superpowers:brainstorming`, architectural
path) as the first of several independent sub-projects needed to get to
launch — the others (dispatcher-facing UI, accounts/auth, customer
onboarding/data ingestion, billing, signup/marketing) are explicitly **out of
scope for this spec** and should each get their own brainstorming pass later.

## Goals

- Multiple carriers' data can coexist in one database with no possibility of
  one tenant's queries returning another tenant's rows, even by accident.
- No new UI, auth, or billing — this is a data-model and service-layer change
  only. The system has zero web/API surface today (everything is scripts
  calling functions directly), so "which tenant" is threaded as an explicit
  function parameter, not resolved from a session/login (that arrives with
  the future accounts/auth sub-project).
- The existing single-tenant seeded data keeps working, as tenant 1.

## Non-goals (explicitly deferred)

- Authentication, sessions, login UI.
- A dispatcher-facing UI of any kind.
- Billing/subscriptions.
- Customer self-service onboarding (CSV upload, ELD/TMS integration) — for
  now, a new tenant's data is seeded/loaded the same way it is today
  (scripts), just parameterized by `organization_id`.
- Per-tenant configuration (e.g., different `CostWeights` per carrier) — out
  of scope for this pass; every tenant shares the same config for now. Worth
  a follow-up once there's more than one real tenant.

## Isolation model

**Shared tables, `organization_id` column** — not schema-per-tenant or
database-per-tenant. This is the standard, cheapest-to-operate approach for
early-stage B2B SaaS, chosen explicitly over the stronger-isolation
alternatives because there's no known compliance requirement forcing a
heavier model yet. Revisit only if a specific customer contractually
requires physical separation.

## Data model changes

New table:

```sql
organizations(id, name, created_at)
```

Every tenant-owned table gets a `organization_id BIGINT NOT NULL REFERENCES organizations(id)`:

`drivers`, `tractors`, `trailers`, `power_units`, `facilities`, `loads`,
`stops`, `load_requirements`, `assignments`, `assignment_stops`,
`dispatch_runs`, `dispatch_decisions`, `dispatcher_overrides`,
`facility_dwell_stats`, `positions`, `hos_clocks` (via its `driver_id` FK's
owning driver — but since `hos_clocks` is queried directly and heavily in
`solver/supply.py`, give it its own `organization_id` column too rather than
requiring a join every time, accepting the small denormalization).

**Stays global, no `organization_id`:** `market_values` — KMA-based market
pricing is industry data, not carrier-specific.

**Uniqueness constraints become composite** (currently global-unique, which
will collide the moment a second tenant is seeded):
- `drivers.cdl_number` → `UNIQUE(organization_id, cdl_number)`
- `tractors.unit_number` → `UNIQUE(organization_id, unit_number)`
- `trailers.unit_number` → `UNIQUE(organization_id, unit_number)`
- `loads.reference_number` → `UNIQUE(organization_id, reference_number)`
- `stops`' existing `UNIQUE(load_id, sequence)` is already load-scoped, no change needed (a load already implies a tenant transitively).

**Migration approach**: consistent with how this project has handled schema
evolution so far (see `docs/DECISIONS.md` — schema changes have been made by
editing `alembic/versions/0001_initial_schema.py` in place, since the project
is pre-release with no real production data), extend migration `0001` rather
than stacking a new one, UNLESS the person implementing this judges the
project has moved past "pre-release, edit in place" — check `docs/DECISIONS.md`
for whether that's changed since this spec was written. If unsure, a new
migration (`0002_multi_tenancy.py`) is the safer default and is *not* wrong,
just a deviation from the established pattern worth noting if taken.

**Existing data**: insert one `organizations` row (name e.g. "Demo Carrier")
and backfill `organization_id` onto every existing row before adding the
`NOT NULL` constraint.

## Service-layer changes

Every function that currently takes `(session, now, ...)` gains an explicit
`organization_id: int` parameter and filters every query by it:

- `dispatch/seed/generate.py` — `run()`, `seed_fleet()`, `seed_loads_for_day()`,
  `seed_facilities()`. (`seed_market_values()` does NOT take `organization_id` —
  it's global.) The CLI gains an `--organization-id` (or `--organization-name`,
  creating one if it doesn't exist) argument.
- `dispatch/solver/supply.py` — `build_supply()`.
- `dispatch/solver/demand.py` — `build_demand()`.
- `dispatch/solver/cycle.py` — `run_dispatch_cycle()`.
- `dispatch/shadow/runner.py` — `run_forever()` (likely needs to loop over
  *all* organizations each tick, running one cycle per tenant — decide this
  explicitly during implementation; it's not resolved here, see Open
  Questions).
- `dispatch/shadow/replay.py` — `replay_day()`, `replay_week()`.
- `dispatch/shadow/overrides.py` — `import_overrides_csv()` (a CSV is
  inherently one tenant's data; the `organization_id` can either be a CLI
  argument or a required CSV column — recommend a CLI argument, keep the CSV
  format unchanged).
- `dispatch/shadow/report.py` — `build_disagreement_report()`.
- `dispatch/shadow/metrics.py` — all four metric functions, plus
  `build_run_metrics()`.

No hidden "current tenant" global or thread-local — matches how the
codebase already threads `now`, `weights`, and `route_provider` explicitly.
This is a deliberate consistency choice, not just caution: implicit ambient
context is exactly the kind of thing that causes cross-tenant data leaks
when someone forgets to set it.

`dispatch/cost/*` and `dispatch/hos/*` and `dispatch/routing/*` need **no
changes** — they're already pure, dependency-free, and operate on
already-assembled domain objects with no direct DB access. Multi-tenancy is
entirely a concern of the DB-touching layer (`db/models`, `solver/supply.py`,
`solver/demand.py`, `solver/cycle.py`, `shadow/*`, `seed/*`).

## Testing strategy

Extend existing fixtures (the `sqlite_session` pattern already used
throughout `tests/`) with a **second organization** specifically to prove
isolation, not just add coverage:

1. Seed two organizations, each with a driver sharing the same `cdl_number`
   — must both persist without a uniqueness violation (proves the composite
   constraint works).
2. `build_supply(session, organization_id=1, ...)` must never return a
   `SupplyUnit` whose underlying `power_unit_id` belongs to organization 2,
   and vice versa — a direct cross-tenant-leak test, not just a shape test.
3. Same pattern for `build_demand`.
4. `run_dispatch_cycle` for organization 1 must not create `Assignment` or
   `DispatchDecision` rows referencing organization 2's loads or power units.
5. Re-run the full existing test suite (115 tests as of this writing) with
   `organization_id` threaded through every fixture helper — every existing
   test should still pass once updated to pass an explicit tenant.

## Open questions

Resolved by the user on 2026-08-23, before plan-writing began:

- **`run_forever` multi-tenant architecture: RESOLVED — one process, loop
  over all tenants.** `run_forever` iterates all organizations each tick,
  running one dispatch cycle per tenant sequentially, in a single process.
  Per-tenant processes were considered and explicitly deferred; revisit if a
  slow/broken tenant's cycle starts blocking others in practice.
- **`CostWeights` per-tenant: RESOLVED — stays global for now.** Matches the
  non-goal stated above. Revisit once a second real tenant actually needs
  different weights.

Still open, not resolved by this spec:

- **Facility deduplication across tenants**: two carriers serving the same
  physical shipper (e.g., the same Walmart DC) will each get their own
  `facilities` row under this design (facilities are tenant-scoped). This is
  simpler and safer for isolation but means no cross-tenant facility/dwell-
  stats sharing even though the underlying physical dwell time is genuinely
  shared. Accepted as a known simplification, not a defect — revisit if
  `facility_dwell_stats` accuracy across tenants ever matters.

## Definition of done for this sub-project

- Migration applies cleanly (up and down) with the new table, columns, and
  composite constraints.
- Existing seeded data migrated to organization 1 without data loss.
- All service-layer functions listed above take and respect
  `organization_id`.
- The cross-tenant-leak tests in the Testing Strategy section above exist
  and pass.
- Full test suite passes.
- `docs/DECISIONS.md` gets a new section recording this as a scope pivot
  (single-tenant internal tool → multi-tenant SaaS foundation), consistent
  with how every prior milestone's decisions were logged.
