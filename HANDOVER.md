# Handover notes

**UPDATE 3 (2026-08-29): multi-tenancy foundation is done — read this first.**
All 5 build-prompt milestones AND the multi-tenancy pivot described below
(UPDATE 2) are now complete, committed, and tested. 23 commits landed since
UPDATE 2 was written; full test suite is **136 passing** (`pytest -q`, ~2 min
against the real test DB layer — see Environment below).

What happened since UPDATE 2:
- The multi-tenancy spec (`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`)
  was approved and implemented in full via `superpowers:writing-plans` →
  execution, per the process UPDATE 2 called for. Every tenant-owned table got
  an `organization_id` FK, threaded explicitly (no ambient tenant context)
  through every DB-touching function. Cross-tenant-leak tests exist for each
  one. Full summary in `docs/DECISIONS.md`'s "Multi-tenancy" section.
- A follow-up hardening pass then found and fixed 5 real bugs, each with a
  regression test: a missing `organizations.name` UNIQUE constraint; CSV
  overrides not validating `run_id`/`load_id` belong to the calling org (a
  genuine cross-tenant leak vector); `coverage_rate` silently returning wrong
  data for a run outside the org; a non-idempotent `seed_market_values`
  (global reference data re-inserting rows and hitting an `IntegrityError`
  when seeding a second organization same-day); and an `AttributeError` in
  `_project_free_state` replaced with a clear error message.
- **Database platform switched to hosted Supabase Postgres** (see
  `docs/DECISIONS.md`'s "Database platform: Supabase" section), replacing the
  locally-run/embedded-Postgres dev path as the normal way to develop. This is
  a connection-string change only — nothing in the schema/ORM is
  Supabase-specific. `example.env` shows the expected URI shape (Session
  pooler, port 5432).
- `docs/erd.md` was updated to reflect the new schema (organizations table,
  Milestone 5's `deadhead_miles`/`loaded_miles` columns).

**What's NOT done yet, in order:**
1. **Pick the next SaaS sub-project.** The multi-tenancy design doc listed 6
   independent sub-projects needed to sell this to other trucking companies;
   multi-tenancy (the foundation) is now done. The other 5 — dispatcher UI,
   accounts/auth, customer onboarding/data ingestion, billing,
   signup/marketing — are still fully unstarted, each needing its own
   `superpowers:brainstorming` pass before a spec/plan. `docs/DECISIONS.md`
   notes Supabase Auth as worth considering when accounts/auth is scoped,
   since it could reduce that sub-project's work — not decided or built yet.
2. **Milestone 1's FMCSA ETHOS cross-validation** (~30 scenarios) is still
   outstanding — needs a human/browser session against
   `eld.fmcsa.dot.gov/HOSRuleTool`. Unrelated to multi-tenancy; low priority
   but never actually done.
3. **Milestone 4's performance gate is still open** (target p99 < 2s at
   150×500, measured p50 ≈ 6.1s). User explicitly chose to move on rather
   than keep chasing it — see `docs/DECISIONS.md`'s "Milestone 4 performance
   gate" section. Don't silently "fix" this with a hard geographic cutoff;
   that reintroduces an anti-pattern invariant 1 rules out.
4. **`dispatch/seed/generate.py` is not idempotent** against a non-empty
   database (fixed IDs like `CDL-100000` always get inserted, so reseeding
   without a schema reset raises `UniqueViolation`). Distinct from the
   `seed_market_values` idempotency bug fixed above. Low priority, noted but
   not fixed.
5. **Milestone 5's low-coverage finding is real, not a solver bug**: a fresh
   shadow-replay demo shows coverage rate declining from 6.2% (day 1) to 3.2%
   (day 7), with `EQUIPMENT_MISMATCH` (~41%) and `MISSED_APPOINTMENT` (~29%)
   dominating infeasibility. Root cause is a `build_demand` gap (loads pile up
   across days rather than clearing) — worth fixing before this could inform
   a real rollout decision, but out of scope unless someone picks it up.

---

**UPDATE 2 (2026-08-23, historical): scope pivot.** All 5 build-prompt
milestones were done (confirmed working end-to-end against real Postgres —
see the "Milestone 5 complete" update below and `docs/DECISIONS.md`). The
user then clarified the actual goal: **this is a SaaS product to be sold to
other trucking companies**, not an internal tool for one carrier. Handled via
`superpowers:brainstorming` (architectural path): 6 independent sub-projects
were identified (multi-tenancy, dispatcher UI, accounts/auth, customer
onboarding/data ingestion, billing, signup/marketing), with multi-tenancy
first since almost everything else depends on it. **This pivot is now done —
see UPDATE 3 above.** The rest of this section is left for historical
context only; do not re-do any of it.

At the time this was written, the spec hadn't yet been reviewed by the user
(only approved conversationally) and nothing had been committed to git. Both
of those are resolved now: the spec was approved, implemented per
`superpowers:writing-plans`, and everything is committed (see `git log`).

---

**UPDATE 1 (historical): Milestone 5 is complete** (CLI entrypoint,
metrics/replay tests, and the gate demo all landed after this doc was first
written — see `docs/DECISIONS.md`'s "Milestone 5" section for what was found
running it). Then a full end-to-end test was run on a clean reseed and
passed (9,000 `dispatch_decisions` = exactly 60×150, invariants 4 and 7 both
confirmed by direct SQL query, not just by trusting the code).

The rest of this file (below) is left as-is as a historical record of the
environment/gotchas, which are still accurate except where UPDATE 3 above
supersedes them (notably: Supabase replaced the embedded-Postgres dev path
as primary).

---

Written mid-Milestone-5 due to context limits in the authoring session. Read
`docs/DECISIONS.md` first — it's the authoritative log of every parameter,
scoping decision, bug fix, and known gap across all milestones, with
rationale. This file is just "where things stand right now" and "what to do
next."

## Status at a glance

| Milestone | Status |
|---|---|
| 0 — Skeleton & domain model | Done, gated |
| 1 — HOS engine | Done, gated. **One open item**: FMCSA ETHOS cross-validation (~30 scenarios) was never run — needs a human/browser session against `eld.fmcsa.dot.gov/HOSRuleTool`. |
| 2 — Routing adapter | Done, gated. 78.7% cache hit rate demo'd. |
| 3 — Cost model | Done, gated. All 8 terms unit-tested, breakdown-sums-exactly verified. |
| 4 — Solver & dispatch cycle | Functionally done, all correctness tests pass. **Performance gate NOT met**: target p99 < 2s at 150×500, measured p50 ≈ 6.1s. User explicitly chose "move on" over spending more time on it — see `docs/DECISIONS.md`'s "Milestone 4 performance gate" section. |
| 5 — Shadow mode | Done, gated. CLI entrypoint, metrics/replay tests, and gate demo all landed. |
| Multi-tenancy foundation | **Done.** See UPDATE 3 above. |

Full test suite: **136 passing**, `pytest -q` takes ~2 minutes. Run via
`make test` (needs the venv's `python`/`pytest` on PATH — see Environment
below) or directly with `.venv/Scripts/pytest.exe -q`.

## Environment — how to get back to a working state

```bash
# venv python/pytest/alembic are at:
.venv/Scripts/python.exe   (or add .venv/Scripts to PATH)

# make (GNU make via winget) is at:
/c/Users/Admin/AppData/Local/Microsoft/WinGet/Packages/ezwinports.make_Microsoft.Winget.Source_8wekyb3d8bbwe/bin
```

**Database: hosted Supabase Postgres is now the normal dev path** (switched
2026-08-23, see `docs/DECISIONS.md`'s "Database platform: Supabase"
section). Set `DATABASE_URL` in your local `.env` (gitignored) — see
`example.env` for the expected URI shape (Session pooler, port 5432,
`*.pooler.supabase.com`; not the Transaction pooler on 6543 or the
IPv6-only Direct connection). Real credentials live only in each
developer's local `.env`.

```bash
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m dispatch.seed.generate --days 7 --loads-per-day 150
```

The automated `pytest` suite (136 tests) does **not** need any of the above
— it's fully SQLite-based via `tests/conftest.py`'s `sqlite_session` fixture.
Only the `scripts/*_demo.py` files and the Milestone 4 perf benchmark need a
real Postgres.

`scripts/devdb.py` (an embedded, no-Docker, no-admin local Postgres) still
exists as a **fully-offline fallback only** — demoted from primary since the
Supabase switch. If you use it: do not run `Stop-Process` / kill-by-name on
`python` processes, since a devdb run is indistinguishable by name from
anything else — find it by port or PID if you need to stop it deliberately.

## Things NOT to re-litigate (already decided, with reasoning in DECISIONS.md)

- HOS engine returns a factual ledger, not dollar costs (Milestone 1 vs.
  architecture §4.2's pseudocode) — deliberate, discussed with the user.
- Sleeper splits scoped to exactly 8/2 and 7/3, applied atomically, never
  auto-elected.
- `explain_cost(breakdown, label)` instead of literal `explain_cost(truck, load)`.
- Team driver pay policy (per-mile/percentage on whole-trip miles; hourly on
  own drive time).
- Milestone 4's min-cost-flow uses a "baseline cost minus discount"
  reformulation instead of phantom-node padding — mathematically verified
  against the required greedy-failure case, don't second-guess it without
  re-deriving the equivalence (it's in `solver/matching.py`'s docstring).
- Milestone 4 performance gate is open, accepted by the user, not a bug to
  silently "fix" by adding a hard geographic cutoff (that would reintroduce
  the exact filtering anti-pattern invariant 1 rules out — see DECISIONS.md
  for why this was explicitly rejected as a shortcut).
- Isolation model is shared tables + `organization_id`, not
  schema-per-tenant or database-per-tenant — chosen explicitly, don't
  re-propose heavier isolation without a compliance requirement driving it.
- No ambient/thread-local "current tenant" — every DB-touching function takes
  an explicit `organization_id` parameter. This is deliberate defense against
  cross-tenant leaks, not an oversight to "clean up."
- `CostWeights` stays global, not per-tenant (YAGNI until a second real
  tenant needs different weights). `run_forever` iterates all organizations
  sequentially in one process, not per-tenant runner processes — both were
  explicit decisions, not defaults left unexamined.
