# Handover notes

**UPDATE 2 (2026-08-23): scope pivot — read this first.** All 5 build-prompt
milestones are done (confirmed working end-to-end against real Postgres —
see the "Milestone 5 complete" update below and `docs/DECISIONS.md`). But the
user then clarified the actual goal: **this is a SaaS product to be sold to
other trucking companies**, not an internal tool for one carrier. That's a
real scope pivot, not a continuation of the build prompt.

Handled via `superpowers:brainstorming` (architectural path): the user and I
identified 6 independent sub-projects needed to reach that goal (multi-
tenancy, dispatcher UI, accounts/auth, customer onboarding/data ingestion,
billing, signup/marketing) and agreed to tackle **multi-tenancy first**,
since almost everything else depends on it. The design was discussed and
approved in chat, then written up as a full spec:

**→ `docs/superpowers/specs/2026-08-23-multi-tenancy-design.md` — read this
next, it's the actual next task.**

**What's NOT done yet, in order:**
1. **The user has not reviewed the written spec document itself** — they
   approved the design conversationally in chat, then asked me to write it
   up and hand over because they were running low on context, before the
   skill's normal "user reviews the written spec" gate happened. **Don't
   skip that gate** — surface the spec to the user (or whoever is acting for
   them) and get explicit sign-off before proceeding, per
   `superpowers:brainstorming`'s process.
2. Once approved, the skill's process says the next and ONLY next step is
   invoking `superpowers:writing-plans` to turn the spec into an
   implementation plan. Do not jump straight to code.
3. Then implement per that plan. Note the spec's "Open Questions" section
   has two decisions explicitly deferred to implementation time (multi-
   tenant runner architecture; whether `CostWeights` goes per-tenant) — ask
   the user, don't guess.
4. This is a real schema change touching ~16 tables. Follow the spec's
   Testing Strategy section exactly — the cross-tenant-leak tests (two
   organizations, prove queries never cross the boundary) are the actual
   point of this sub-project, not just adding a column.

**Nothing has been committed to git.** This whole project — all 5 milestones
plus this spec — is sitting as uncommitted/untracked files (confirmed via
`git status` mid-session). No one has asked me to commit, so I haven't. If
you pick this up, that's a decision point for you: check with the user
before making the first commit, and probably don't make it a commit that
mixes "5 milestones of build-prompt work" with "start of multi-tenancy" —
consider whether the user wants the build-prompt work committed as its own
checkpoint first.

---

**UPDATE 1: Milestone 5 is now complete** (CLI entrypoint, metrics/replay
tests, and the gate demo all landed after this doc was written — see
`docs/DECISIONS.md`'s "Milestone 5" section for what was found running it).
Then a full end-to-end test was run on a clean reseed and passed (9,000
`dispatch_decisions` = exactly 60×150, invariants 4 and 7 both confirmed by
direct SQL query, not just by trusting the code). One rough edge found and
documented, not fixed: `dispatch/seed/generate.py` is not idempotent against
a non-empty database (it always inserts fixed IDs like `CDL-100000`, so
reseeding without a schema reset fails with a `UniqueViolation`) — worth
knowing about, low priority, unrelated to the multi-tenancy work above.

The rest of this file (below) is left as-is as a historical record of the
environment/gotchas, which are still accurate. All 5 milestones from the
build prompt are done; the *only* open work is the multi-tenancy pivot
described above.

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
| 4 — Solver & dispatch cycle | Functionally done, all correctness tests pass (including the required greedy-failure and projected-availability cases). **Performance gate NOT met**: target p99 < 2s at 150×500, measured p50 ≈ 6.1s. User was asked and explicitly chose "move on to Milestone 5 now" over spending more time on it — see `docs/DECISIONS.md`'s "Milestone 4 performance gate" section for full root-cause writeup (compact synthetic geography, `dataclasses.replace()` fixed, multiprocessing tried and reverted — made things worse on Windows). |
| 5 — Shadow mode | **In progress, this is where to resume.** See below. |

Full test suite: **106 passing**, `pytest -q` takes ~4.5s. Run via `make test`
(needs the venv's `python`/`pytest` on PATH — see Environment below) or
directly with `.venv/Scripts/pytest.exe -q`.

## Milestone 5 — exactly where it stands

Built and tested:
- `src/dispatch/shadow/overrides.py` — `import_overrides_csv()`, CSV → `dispatcher_overrides` rows. Tested (`tests/shadow/test_report_and_overrides.py`).
- `src/dispatch/shadow/report.py` — `build_disagreement_report()`, the Milestone 5 gate's core logic: compares the solver's chosen pairing against a logged human override, dollar delta, and a stated reason (missing-constraint vs. genuinely-cheaper vs. infeasible-per-solver). Tested, 2 scenarios (cheaper human choice, infeasible human choice).
- `src/dispatch/shadow/metrics.py` — `infeasibility_rate_by_reason`, `coverage_rate`, `projected_empty_mile_pct`, `solver_latency_ms`, `build_run_metrics`. **Not yet tested.**
- `src/dispatch/shadow/runner.py` — `run_forever()`, the scheduled-loop runner. **Not yet tested**, not wired to a CLI entrypoint.
- `src/dispatch/shadow/replay.py` — `replay_day()` / `replay_week()`. **Not yet tested**, no `__main__` block.

Schema change made along the way: `dispatch_decisions` gained `deadhead_miles`
and `loaded_miles` (float, nullable) columns — needed because
`projected_empty_mile_pct` can't be computed from `cost_breakdown` (which is
dollars, not miles, and must keep summing exactly to `cost_cents` per
invariant 5). Updated in three places, all already done:
`db/models/audit.py`, `alembic/versions/0001_initial_schema.py` (edited in
place, not a new migration — see "schema evolution" note below), and
`solver/types.py`'s `PairEvaluation` + `solver/feasibility.py` +
`solver/cycle.py` populate/persist them. **If you add more schema fields
during the rest of Milestone 5, keep editing migration `0001` in place**
(this project is still pre-release; every prior milestone did the same
rather than stacking incremental migrations — see DECISIONS.md's Milestone 0
note). Remember to `alembic downgrade base && alembic upgrade head` and
reseed after any such edit, on whatever Postgres you're using.

### What's actually left to close Milestone 5's gate

The build prompt's gate is: **"replay a seeded week and produce the
disagreement report."** Concretely, still needed:

1. **A `__main__` entrypoint in `replay.py`** (or a new `scripts/shadow_replay_demo.py`,
   consistent with how every other milestone got a `scripts/*_demo.py`) that:
   - Seeds a week if not already seeded (`python -m dispatch.seed.generate --days 7 --loads-per-day 150` —
     **use the default 60-unit fleet for this, not the 150-unit perf-test config** — the perf
     benchmark and the shadow-replay gate want different seed shapes).
   - Calls `replay_week(session, route_provider, start_day, cycles_per_day=1)`.
   - Generates a small synthetic overrides CSV (a handful of rows referencing
     real `run_id`/`load_id`/`power_unit_id` values from the replay's own
     `dispatch_decisions`, since there's no real historical dispatcher data
     to import) — or hand-write one fixture CSV under `docs/` or `scripts/`
     if that's simpler. The build prompt only requires the ingest *path* to
     exist and be exercised, not real production override data.
   - Calls `import_overrides_csv()`, then `build_disagreement_report()` for
     each day's run(s), and prints the result (mirror the `explain_cost` /
     `routing_cache_demo.py` style: plain, readable stdout).
   - Wire this up as the `Makefile`'s `shadow-replay` target actually calling
     it (currently the Makefile target references
     `python -m dispatch.shadow.replay --days 7`, which will fail — `replay.py`
     has no CLI parsing yet).
2. **Tests for `metrics.py`** — at minimum, one test per function against
   `sqlite_session`, following the exact pattern in
   `tests/shadow/test_report_and_overrides.py` (a `DispatchRun` +
   a few `DispatchDecision` rows, assert the computed rate/percentage).
3. **A light integration test for `replay_day`/`replay_week`** — reuse the
   fixture-building helpers already in `tests/solver/test_cycle.py`
   (`_make_power_unit`, `_make_load`) to seed a tiny scenario across a couple
   of days and assert `replay_week` produces the right number of
   `DispatchRun` rows.
4. Update `README.md` and `docs/DECISIONS.md` with a Milestone 5 section
   (every prior milestone got one — follow that pattern) once the above is
   done, then report the gate result to the user honestly (per how Milestone
   4's gate miss was handled — don't fabricate a pass).

None of this is architecturally uncertain — the hard design decisions for
Milestone 5 were made in `report.py`'s reasoning already. It's straight
execution from here.

## Environment — how to get back to a working state

This machine has no system Python/Docker; everything runs through a project
venv and an embedded (no-admin, no-Docker) Postgres. Full detail in
`docs/DECISIONS.md`'s "Environment notes" section. Quick reference:

```bash
# venv python/pytest/alembic are at:
.venv/Scripts/python.exe   (or add .venv/Scripts to PATH)

# make (GNU make via winget) is at:
/c/Users/Admin/AppData/Local/Microsoft/WinGet/Packages/ezwinports.make_Microsoft.Winget.Source_8wekyb3d8bbwe/bin

# the embedded Postgres dev DB was KILLED partway through this session
# (an accidental `Stop-Process python` during a benchmarking detour killed
# it alongside a runaway benchmark process). Restart it:
.venv/Scripts/python.exe scripts/devdb.py .devdb
# then read its output file (or stdout if foregrounded) for the line:
#   DEVDB_URI=postgresql://postgres:@127.0.0.1:<port>/postgres
# the "dispatch" database already exists inside that data dir (.devdb/,
# gitignored) IF it hadn't been dropped — check first:
#   psql-equivalent: python -c "import psycopg; psycopg.connect('postgresql://postgres:@127.0.0.1:<port>/dispatch')"
# if the dispatch DB is gone, recreate it (see docs/DECISIONS.md M0 section
# for the exact CREATE DATABASE snippet) then:
export DATABASE_URL="postgresql+psycopg://postgres:@127.0.0.1:<port>/dispatch"
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m dispatch.seed.generate --days 7 --loads-per-day 150
```

The automated `pytest` suite (106 tests) does **not** need any of the above —
it's fully SQLite-based via `tests/conftest.py`'s `sqlite_session` fixture
and runs offline in ~4.5s. Only the `scripts/*_demo.py` files and the
Milestone 4 perf benchmark need the real Postgres.

**Do not run `Stop-Process` / kill-by-name on `python` processes** — this
session's devdb runs as a plain `python.exe` process indistinguishable by
name from anything else; that's exactly how it got killed once already.
Find it by port or PID if you need to stop it deliberately.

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
