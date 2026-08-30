# Handover notes

**UPDATE 6 (2026-08-30): fully implemented and reviewed; PR is blocked on
interactive GitHub auth — read this first.** Everything in UPDATE 5 below
still applies (all 19 tasks done). Since UPDATE 5 was written, a final
whole-branch review found 3 Critical + 7 Important integration-level defects
invisible to per-task review (no CORS on the override endpoint; two
unauthenticated internet-reachable write endpoints; a race condition letting
duplicate `TENTATIVE`/`COMMITTED` `Assignment` rows accumulate, already
latent via the pre-existing `shadow/runner.py::run_forever`). **All 10 were
fixed in one fix wave and independently re-verified clean** — 7 new commits,
test count grew from 172→182 (Python) and 5→7 (frontend). Every fix and the
controller's ruling on each is in `git log` on this branch (SDD workspace
already deleted; git history is the record now).

The user chose **push + PR** (option 2 of `superpowers:finishing-a-development-branch`).
Both suites were re-verified green on the current tree first. Blocked on:
1. **No git remote existed at all.** User provided
   `https://github.com/Martinho31/project.git`; `origin` has been added.
2. **No `gh` CLI.** Installed via `winget install --id GitHub.cli -e --source winget`
   (had to pin `--source winget`; the default `msstore` source failed on a
   cert error). Installed at `C:\Program Files\GitHub CLI\gh.exe` — not yet
   on this session's `PATH`, use the full path.
3. **`gh auth login` is required and is interactive** (browser-based) — a
   non-interactive session can't complete it. **Waiting on the user** to run
   it themselves (they can use Claude Code's `!` prefix to run it in-session):
   `"/c/Program Files/GitHub CLI/gh.exe" auth login` — accept the offer to
   set up git credential integration, since that's what unblocks step 4.
4. **`git push -u origin master` hung and timed out** (60s) — Git Credential
   Manager (`credential.helper = manager-core`) tried to pop an interactive
   browser/GUI prompt this session can't answer. Once step 3 completes (and
   its credential-helper setup is accepted), retry: `git push -u origin master`,
   then `git push -u origin worktree-dispatcher-ui`, then create the PR
   (`gh pr create --title ... --body ... --base master --head worktree-dispatcher-ui`,
   or however the resuming session prefers).

**To resume:** confirm `gh auth status` shows logged in, then retry the two
pushes above and create the PR. If a fresh session picks this up, everything
else needed is in UPDATE 5 below and in `git log` — no other planning
artifacts remain (SDD ledger was deleted once the final review passed).

---

**UPDATE 5 (2026-08-29): dispatcher UI is DONE — read this first.** All 19
tasks of `docs/superpowers/plans/2026-08-29-dispatcher-ui-implementation.md`
are complete, reviewed, and committed (this supersedes UPDATE 4 below, which
was written mid-Task-18; UPDATE 4 is left in place as historical record, same
as UPDATE 3 was left below UPDATE 4). **master itself is still untouched by
this work** — this is still the `worktree-dispatcher-ui` branch in
`.claude/worktrees/dispatcher-ui`; nothing here has merged yet. That's a
merge decision for a human, not something this task does.

**Status right now, as of this exact line:** all 19 tasks are done and
individually reviewed. A final whole-branch review (dispatched on the most
capable available model, covering integration/cross-cutting concerns a
per-task review can't see — e.g. the full new-load and override flows
traced end-to-end across tasks) is in progress against
`git range cff9d32..7927dd6`. If you're reading this while that review is
still running: check `.superpowers/sdd/2026-08-29-dispatcher-ui-implementation/progress.md`'s
last lines for its outcome — either "ready to merge" (workspace gets
deleted, branch handed to `superpowers:finishing-a-development-branch`), or
one fix wave plus one scoped re-review if it found something, per the SDD
process. Nothing below this paragraph has changed because of that review yet.

**What was built, in full:**
- **Schema**: `drivers.email`, `dispatch_runs.trigger_reason`
  (`new_load`|`backlog_sweep`), `assignments.state = 'SUPERSEDED'` (data-level
  enum value, not a migration) and `assignments.override_reason TEXT` — all
  on migration `0001` edited in place, per this project's established
  pre-release pattern.
- **`src/dispatch/live/`** (new package): `commit.py`
  (TENTATIVE→COMMITTED), `notify.py` (Resend email, never raises),
  `agent.py` (`run_live_cycle`, the live-cycle entrypoint), `alternatives.py`
  (ranked feasible alternatives for the override panel), `override.py` (the
  human-override write path), `sweep.py` (the backlog sweep), and `auth.py`
  (Supabase JWT verification — adversarially security-reviewed, held up
  clean: algorithm allowlist present, audience checked, every failure mode
  traced to fail closed).
- **Three Vercel Python Functions under `api/`**: `dispatch_agent.py`
  (new-load webhook), `dispatch_sweep.py` (Cron backlog sweep),
  `dispatch_override.py` (JWT-gated write endpoint), plus `vercel.json`.
- **Two raw SQL scripts under `supabase/sql/`**: `profiles` table + RLS read
  policies, and the new-load Postgres trigger + `pg_net` webhook — both
  independently schema-verified against the Alembic migration during review.
- **The full Next.js app under `web/`**: scaffold + Supabase client
  utilities, login page + route-guarding middleware, the split-view
  dashboard (always-visible exceptions panel with three-way staleness
  classification, plus a live assignment feed, both Supabase-Realtime-driven),
  and the override side panel (ranked alternatives, optional reason field,
  calls `api/dispatch_override.py`) with Vitest component tests.
- **Full-suite verification, run fresh for this update**:
  `.venv/Scripts/pytest.exe -q` → **172 passed**, 4 warnings (all
  `InsecureKeyLengthWarning` from short test-only JWT secrets in
  `tests/live/test_auth.py`, harmless). `cd web && npm run test` → **5
  passed** (`OverridePanel.test.tsx`). `npm run build` → production build
  succeeded (`/dashboard`, `/login`, middleware all compiled clean).

**A pattern worth knowing about if you touch this codebase's tests again**
(carried forward from UPDATE 4, now fully resolved): five separate tasks (4,
6, 7, 9, and — proactively, before review — 8) each initially had a
cross-tenant/scoping test that passed *coincidentally* rather than
structurally, because two organizations' (or two subjects') test data
happened to have some other globally-unique field (a `run_id`, a primary
key, or just "one side has zero rows of any kind") that would have
disambiguated the result even with the real scoping filter deleted from the
code under test. All 5 were caught and fixed (2 by the reviewer, 2 by the
implementer proactively self-catching before review, 1 during the
pre-execution self-consistency scan). The lesson that's worth keeping past
this sub-project: the only test that actually proves an `organization_id`
filter is load-bearing is one that reuses the *same* real row identifiers
across both organizations and varies only the org argument. Ask "would this
test still pass if the relevant check were deleted from the code?" — if
yes, it isn't proving what its name claims. Full detail and the fix pattern
used each time is in the SDD ledger,
`.superpowers/sdd/2026-08-29-dispatcher-ui-implementation/progress.md`
(git-ignored, worktree-local).

**The `.env.*` permission-guardrail gap is still real and still
unresolved.** This machine's Claude Code permission settings
(`C:/Users/Admin/.claude/settings.json`) have a deny rule blocking any tool
— Read, Write, Bash, PowerShell — from touching `.env.*` files, including a
plain example/template file with no real secrets. `web/.env.local.example`
(specified in Task 15) still does not exist in the repo; it was independently
re-confirmed blocked in this task too — no agent in this session can create
it. **A human needs to create `web/.env.local.example` by hand**, with
exactly this content:

```
# From your Supabase project's Settings > API.
NEXT_PUBLIC_SUPABASE_URL=
NEXT_PUBLIC_SUPABASE_ANON_KEY=

# The deployed URL of the separate api/ Vercel project (Tasks 10-13).
NEXT_PUBLIC_DISPATCH_OVERRIDE_URL=
```

If you plan to have an agent create real `.env.local` files (not just
examples) later, adjust this permission rule first and decide deliberately
whether that's what you want — it exists for a reason.

**`shadow/runner.py::run_forever` must NOT be run concurrently with the live
agent once an organization goes live.** It writes a fresh TENTATIVE
Assignment every cycle tick and never commits any of them, which is exactly
what produces orphaned TENTATIVE rows for a load (final-review finding C3).
`commit_covered_assignments` now cleans those orphans up as a defensive
measure, but running both against the same data at once is still the
scenario to avoid, not something to rely on cleanup for.

**Manual steps still required before the dispatcher UI is truly live** (none
of these are automatable by `pytest`/this plan — someone has to do them
against a real Supabase + Vercel setup by hand):
1. Apply both `supabase/sql/*.sql` scripts against the real Supabase project
   (`psql "$DATABASE_URL" -f supabase/sql/002_profiles_and_rls.sql` and
   `003_new_load_webhook_trigger.sql`, or run them in the Supabase SQL
   editor) — not covered by Alembic, see each script's own header comment
   for why.
2. Insert a `profiles` row for the first real user by hand — there is no
   self-service signup in v1 (explicit non-goal). See `README.md`'s
   Dispatcher UI section for the exact `insert into public.profiles ...` SQL.
3. Create `web/.env.local.example` per the exact content above, then each
   developer's real `web/.env.local` from it.
4. Deploy **both** Vercel projects (`api/` and `web/` are separate projects,
   not one — see `docs/DECISIONS.md`'s "Dispatcher UI" section for why) with
   their respective env vars: `api/` needs `DATABASE_URL`,
   `resend_api_key`/`resend_from_address`, `supabase_jwt_secret`; `web/`
   needs the three vars in the template above.
5. Wire the real `RouteProvider` in `api/dispatch_agent.py` and
   `api/dispatch_sweep.py` — both currently use `StubRouteProvider`
   (haversine × 1.25), matching every other automated code path in this
   project (see `README.md`'s "Swapping providers later" section); swapping
   to `ValhallaRouteProvider` (or a real ELD/routing integration) for a live
   deployment is a config change, not a rewrite, but hasn't been done.
6. Confirm the exact Vercel Python runtime convention (`api/*.py` as Flask
   WSGI apps, per `vercel.json` and each function's own `requirements.txt`)
   against Vercel's *current* docs at deploy time — this was implemented
   against documented patterns, not verified against a live deploy, since no
   deploy has happened yet in this session. **Two specific unverified risks
   flagged by the final whole-branch review (finding I5), neither fixable
   without an actual Vercel deploy this environment can't perform:**
   (a) `vercel.json`'s `"runtime": "@vercel/python"` has no pinned version —
   confirm Vercel's current syntax still accepts this unversioned form before
   relying on it. (b) `api/requirements.txt`'s `-e .` pulls the *entire*
   `dispatch` package's dependency set (including `ortools`, alone ~100MB)
   into all three of these small functions. This risks the deployment bundle
   exceeding Vercel's Python function size limit, and is unnecessary bloat —
   `api/dispatch_agent.py`/`dispatch_sweep.py`/`dispatch_override.py` only
   actually need a small slice of `dispatch` (db models/session, `live/`,
   `routing/stub`), not the solver. Before a real deploy, replace `-e .`
   with a hand-picked, slimmer dependency list for `api/` specifically —
   do not assume the full `pyproject.toml` dependency set is required here.
7. Run the manual end-to-end verification in `README.md`'s new "Manual
   verification" subsection (insert a real load, confirm the webhook fires,
   confirm the email arrives, confirm the dashboard updates live via
   Realtime) — the equivalent of the shadow-mode gate demo every prior
   milestone got. Not yet run; requires a live Supabase + Vercel deployment
   per steps 1-4 above.

**What's still deferred, per the spec's own non-goals** (unchanged from
UPDATE 4, not touched by this sub-project and not expected to be): full
accounts/auth (invites, role management, billing tie-in — only enough
Supabase-Auth login to gate the UI per-organization was built); a
driver-facing app/portal (drivers get an email, not a screen); true
event-driven "driver becomes available" triggering (v1 uses the periodic
backlog sweep instead — see `docs/DECISIONS.md`); and the other four SaaS
sub-projects from the original multi-tenancy pivot (accounts/auth, customer
onboarding/data ingestion, billing, signup/marketing) — each still needs its
own `superpowers:brainstorming` pass before a spec/plan, per UPDATE 3's
original list below.

---

**UPDATE 4 (2026-08-29): dispatcher UI is mid-implementation — read this
first if you're on the `worktree-dispatcher-ui` branch.** This branch is an
isolated worktree (`.claude/worktrees/dispatcher-ui`, created via
`superpowers:using-git-worktrees`) executing
`docs/superpowers/plans/2026-08-29-dispatcher-ui-implementation.md` via
`superpowers:subagent-driven-development`, on top of everything in UPDATE 3
below. **master itself is untouched by this work** — nothing here has
merged yet.

**Where things stand, precisely (last refreshed mid-Task-18):** Tasks 1-17
of the plan's 19 are complete, reviewed, and committed. Task 18 (the
override side panel + Vitest component tests — the last major frontend
piece) is in progress. Only Task 19 (docs/final verification) will remain
after it. **The authoritative, resumable record of exactly what's done is
the SDD ledger**, not this file:
`.superpowers/sdd/2026-08-29-dispatcher-ui-implementation/progress.md`
(git-ignored, worktree-local). If you're picking this up cold — as another
session, or after a compaction — read that ledger first; it names every
commit, every review finding, and every ruling made along the way. This
paragraph is a snapshot, that file is the source of truth.

**What's been built, backend (`src/dispatch/live/`, a new package):**
`commit.py` (TENTATIVE→COMMITTED assignment transitions), `notify.py`
(Resend email, never raises), `agent.py` (`run_live_cycle`, the live-cycle
entrypoint — deviates from the plan's literal text for `uncovered_load_ids`,
a genuine bug in the plan itself found and fixed during implementation,
ruled on in the ledger), `alternatives.py` (ranked feasible alternatives),
`override.py` (the human-override write path), and `auth.py` (Supabase JWT
verification — this one got an explicit adversarial security review, not
just a spec-compliance pass; it held up clean: algorithm allowlist present,
audience checked, every failure mode traced to fail closed). Schema
additions and `resend`/`PyJWT` deps also landed (Tasks 1-3).

**What's been built, infrastructure:** three Python Vercel Functions under
`api/` (`dispatch_agent.py` the new-load webhook, `dispatch_sweep.py` the
Cron backlog sweep, `dispatch_override.py` the JWT-gated write endpoint),
`vercel.json`, and two raw SQL scripts under `supabase/sql/` (`profiles`
table + RLS read policies, and the new-load Postgres trigger + `pg_net`
webhook) — both independently schema-verified against the Alembic
migration during review, not just trusted from the implementer's claim.

**What's been built, frontend (`web/`, a new Next.js App Router app):**
scaffold + Supabase client utilities (Task 15), login page + route-guarding
middleware (Task 16), the split-view dashboard — an always-visible
exceptions panel (with three-way staleness classification: evaluated
infeasible / never-evaluated-but-recent / never-evaluated-and-stale, the
last one flagging a possible failed webhook) plus a live assignment feed,
both Supabase-Realtime-driven (Task 17). Task 18 (in progress) adds the
override side panel that calls `api/dispatch_override.py`.

**A pattern worth knowing about if you touch this codebase's tests again:**
five separate tasks (4, 6, 7, 9, and — proactively, before review — 8) each
initially had a cross-tenant/scoping test that passed *coincidentally*
rather than structurally, because two organizations' (or two subjects')
test data happened to have some other globally-unique field (a `run_id`, a
primary key, or just "one side has zero rows of any kind") that would have
disambiguated the result even with the real scoping filter deleted from the
code under test. Ask: "would this test still pass if the relevant check
were deleted from the code?" — if yes, it isn't proving what its name
claims. Full detail and the fix pattern used each time is in the ledger.

**A real environment constraint hit mid-plan, not a code issue:** this
machine's Claude Code permission settings (`C:/Users/Admin/.claude/settings.json`)
have a deny rule blocking any tool — Read, Write, Bash, PowerShell — from
touching `.env.*` files. This means `web/.env.local.example` (a template
with no real secrets, specified in Task 15) could not be created by any
agent in this session, including the controller session itself (verified
directly, not just trusted from a subagent's claim). **You need to create
it by hand** — exact two-line-per-var content is in Task 15's brief
(`.superpowers/sdd/.../task-15-brief.md`, Step 7) or just ask whoever
resumes this to regenerate it from `docs/superpowers/plans/2026-08-29-dispatcher-ui-implementation.md`'s
Task 15 section. If you plan to have an agent create real `.env.local`
files (not just examples) later, you'll need to adjust this permission rule
first and decide if that's actually what you want — it exists for a reason.

**To resume:** re-invoke `superpowers:subagent-driven-development` with the
plan file path; it reads the ledger, sees which tasks have completion
lines, and resumes at the first one without one (or mid-fix-round, if the
ledger's last entry is a fix round rather than a completion line).

**What's still fully manual/unbuilt regardless of how far the plan gets**:
the Supabase-side `profiles` table + RLS policies (Task 12) and the new-load
Postgres trigger (Task 14) are raw SQL scripts checked into `supabase/sql/`,
not something `pytest` or this plan's automation applies — someone has to
run them against a real Supabase project by hand, and insert the first
`profiles` row manually (no self-service signup exists). The exact Vercel
Python runtime convention used for `api/*.py` (Flask WSGI apps) is based on
documented patterns, not verified against a live deploy. Task 19 (docs/
final verification, not yet reached) is supposed to flag this explicitly
again once the plan completes, but it's worth knowing now too.

---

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
