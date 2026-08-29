# Dispatcher UI design

**Status:** Approved by user in chat (2026-08-29). One correction made during
planning (2026-08-29), also approved: the live/override write path uses the
existing `assignments` table instead of new `dispatch_decisions` columns —
see the note in Data model changes and Screens below. Next step:
`writing-plans` to produce an implementation plan.

## Context

The build prompt's five milestones and the multi-tenancy foundation
(`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`) are both
complete — see `docs/DECISIONS.md` and `HANDOVER.md`. That spec explicitly
deferred five sub-projects needed to sell this as a SaaS product: dispatcher
UI, accounts/auth, customer onboarding, billing, signup/marketing. This spec
covers the first of those: **dispatcher UI**.

The product intent, clarified by the user: this is an **agentic dispatcher**.
It assigns loads to company drivers automatically, eliminating the need for a
human to compute and assign loads manually. This is a materially different
product than "a UI for reviewing solver suggestions" — the solver's output
*is* the operational plan, not a recommendation awaiting approval. A person's
role shifts from doing the dispatching to overseeing it: watching live
assignments as they happen and overriding any of them if something looks
wrong.

Today there is **no web/API surface at all** — everything is Python scripts
calling functions directly against a Supabase Postgres database, and the
solver only runs in shadow mode (logs `dispatch_decisions`, never tells a
driver anything).

## Goals

- New loads get assigned to a driver automatically, live, using the existing
  cost-based solver (`run_dispatch_cycle` and everything under it) — not a
  simplified distance-only rule. The solver already accounts for proximity
  (deadhead miles) as one of its eight cost terms; this project does not
  change solver logic.
- The assigned driver gets a simple email notification with load details.
- A person at the trucking company can watch every assignment live and
  override any of them, seeing the agent's full reasoning and every other
  feasible driver ranked by cost, with an optional reason field.
- Exceptions (no feasible driver, solver error) surface clearly and stay
  visible until resolved — they must never silently disappear into a feed of
  successful assignments.
- Minimal per-tenant auth, scoped to `organization_id`, gates access — full
  accounts/auth (invites, roles, billing tie-in) stays future work.

## Non-goals (explicitly deferred)

- Full accounts/auth: invites, role management, billing tie-in. This spec
  builds only enough login to gate the UI per-organization.
- A driver-facing app/portal. Drivers get an email; they don't get a screen.
- Customer self-service onboarding, billing, signup/marketing — unchanged
  from the multi-tenancy spec's non-goals.
- Changing the solver's assignment logic itself (cost weights, feasibility
  rules) — out of scope; this project is entirely about triggering the
  existing solver live and building the oversight surface around it.
- SMS notifications — email only for v1.
- True event-driven triggering for "driver becomes available" — see
  Architecture below; v1 uses a periodic sweep for that specific gap, not a
  new DB event.

## Architecture

```
New load posted (Supabase Postgres: loads INSERT)
        │  Postgres trigger → Supabase Database Webhook (HTTP POST)
        ▼
Vercel Function (Python runtime) — "dispatch-agent"
  imports the existing `dispatch` package directly, calls
  run_dispatch_cycle(session, organization_id, ...) the same way
  shadow/runner.py already does, but writes are live (not shadow):
        │
        ├─ covered loads → run_dispatch_cycle already writes a
        │            TENTATIVE Assignment per chosen pair (existing
        │            behavior, unchanged); the live wrapper transitions
        │            each to COMMITTED (created_by='SOLVER',
        │            committed_at=now) and sets the Load's status to
        │            COVERED — this Assignment IS the live operational
        │            record; sends assignment email (Resend)
        └─ uncovered loads (no feasible/affordable pair this cycle) →
                               DispatchDecision rows already record why
                               (feasible=false + reason, as today); Load
                               stays status=NEW, no Assignment, no email
                               — surfaces as an exception until the next
                               trigger (new load event or backlog sweep)
                               resolves it
        ▼
Supabase Postgres (single source of truth)
        ▲
        │  Supabase Realtime subscription (live updates, no polling)
        ▼
Next.js app (Vercel) — dispatcher-facing UI
  - Supabase Auth (email/password, scoped to organization_id)
  - Split-view dashboard: always-visible exceptions panel + live
    assignment feed (reads committed Assignments, joined to their
    DispatchDecision for cost/reasoning context)
  - Override action → side panel (agent's reasoning, ranked
    alternative drivers, optional reason) → writes a NEW Assignment
    row (state=COMMITTED, created_by='DISPATCHER:{user_id}',
    committed_at=now) for the chosen alternative; the agent's prior
    Assignment for that load transitions to a new state=SUPERSEDED
    (distinct from CANCELLED, which means the load itself was
    cancelled, not reassigned) — this reuses the assignments table's
    own state machine rather than adding parallel columns to
    dispatch_decisions

Separate, low-frequency path (closes the "driver becomes available"
gap — see Open Questions in the prior spec's spirit, resolved here):
  Scheduled job (e.g. Vercel Cron, every few minutes) re-runs
  run_dispatch_cycle ONLY for organizations with at least one
  outstanding "no feasible driver" exception — not a full sweep of
  everything, just retrying the current backlog. Uses the same
  dispatch-agent code path as the webhook trigger.
```

The Python solver package itself is untouched. The Vercel Function and the
scheduled sweep are both thin entrypoints around `run_dispatch_cycle`,
`build_supply`, and `build_demand` — the same functions `shadow/runner.py`
already calls, just triggered per-event (or per-sweep) instead of on a fixed
loop, with shadow/dry-run effectively off.

**Why this shape:** matches the chosen stack (Next.js + Vercel, direct
Supabase, no new persistent worker process to host/monitor). Reusing the
solver code directly, rather than reimplementing any of it behind an API,
keeps the tested Milestone 3/4 logic as the single source of truth for
assignment decisions.

## Data model changes

- `drivers.email TEXT` (nullable) — needed for the notification. Not
  backfilled for existing seeded drivers; a driver without an email simply
  gets no notification (surfaced as a badge, not an error — see Error
  handling).
- `assignments.state` gains a new value, `SUPERSEDED` (alongside the existing
  `TENTATIVE`/`OFFERED`/`COMMITTED`/`EN_ROUTE`/`COMPLETED`/`CANCELLED`) — set
  on the agent's prior `Assignment` for a load when a human override commits
  a replacement. Per `enums.py`'s own documented pattern (`native_enum=False`),
  this is a data-level change, not a schema migration. `created_by` already
  accepts `"SOLVER"` or `"DISPATCHER:{id}"` per its existing docstring, and
  `committed_at` already exists for exactly this purpose — both already
  populated by `run_dispatch_cycle` today (it writes `created_by="SOLVER"`
  on every `TENTATIVE` Assignment already; only the live wrapper's
  TENTATIVE→COMMITTED transition and the override path are new behavior).
- `assignments.override_reason TEXT` (new, nullable) — the override panel's
  optional free-text reason field has nowhere else to live.
  `dispatch_decisions` is unchanged — it
  stays purely the solver's evaluated-pairs audit log, which the UI queries
  (filtered by `run_id`, `feasible=True`, ordered by `cost_cents`) to build
  the override panel's ranked-alternatives list and the agent's reasoning
  display, but never writes to directly from the UI.
- `dispatch_runs.trigger_reason` — new small enum/text column: `new_load` |
  `backlog_sweep`. Lets the UI (and anyone debugging) see why a given run
  happened.
- Migration: per this project's established pattern (see `docs/DECISIONS.md`
  and the multi-tenancy spec), edit migration `0001` in place rather than
  stacking a new one, unless whoever implements this judges the project has
  moved past "pre-release, edit in place" — check `docs/DECISIONS.md` for
  whether that's changed since this was written.
- Postgres trigger + Supabase Database Webhook: fires on `loads` INSERT.
  Exact trigger definition (which columns matter, whether it needs a WHERE
  clause) is an implementation detail for the plan, not resolved here.

## Screens and interaction (validated visually with the user)

**Main dashboard — split view.** Two always-visible regions: a "Needs you"
panel listing current exceptions (loads with no feasible driver, or failed
runs), and a live feed below/beside it showing assignments as they happen
(agent assignments and human overrides both appear, visually distinguished).
Chosen specifically because exceptions must never get buried under a
scrolling feed of successful assignments — a single unified feed (considered
and rejected) risked exactly that.

**Override flow — side panel with full context.** Clicking "Override" (on a
live assignment) or "Resolve" (on an exception) opens a side panel showing:
the load, the agent's chosen driver and its cost reasoning (cost, empty
miles, read from that `DispatchDecision` row), every other feasible driver
ranked by cost (a fresh query over `DispatchDecision` rows for the same
`run_id`/`load_id`, `feasible=True`, ordered by `cost_cents` — not
`shadow/report.py`'s `build_disagreement_report`, which is a different,
retrospective CSV-override report, not a live ranked-alternatives view), an
"Assign" action per alternative, and an optional free-text reason field.
Confirming writes a new `Assignment` (`state=COMMITTED`,
`created_by='DISPATCHER:{user_id}'`) and marks the agent's prior Assignment
for that load `state=SUPERSEDED`. An inline-dropdown alternative (faster but
shows less context) was considered and rejected in favor of this fuller
view.

Nav structure, driver/load list screens, and settings/auth screens are not
visually validated — normal implementation-time detail, follow existing
patterns from the split-view/override-panel decisions above.

## Error handling

- **Solver reports infeasibility for a load** (no affordable/feasible pair
  this cycle) — this is already the normal path today: `DispatchDecision`
  rows record every evaluated pair and why, `DispatchRun` is written
  regardless. Nothing new to build here — the load's `status` simply stays
  `NEW` (no `Assignment` created for it), which is exactly what the
  exceptions panel and the backlog sweep both key off. Not treated as a bug.
- **Function raises/times out before `run_dispatch_cycle` commits anything**
  — no `DispatchRun` gets written at all for that trigger. The UI needs a
  staleness check ("load posted >N minutes ago, no run yet") so this
  surfaces as an exception too, rather than looking like nothing happened.
- **Email send fails** (Resend error) — the assignment itself still stands
  (already committed); shown as a small "notification failed" badge on that
  row, not blocking or reverting the assignment.
- **Driver has no email on file** — same badge treatment as an email-send
  failure; the assignment is still made.
- **Two people override the same load near-simultaneously** — last write
  wins: whichever override transaction commits second finds the load's
  `Assignment` already `SUPERSEDED`-or-`COMMITTED` by the other and simply
  supersedes it again. Accepted for v1; not worth optimistic-locking
  machinery until observed as a real problem.
- **Backlog sweep and a new-load webhook fire for the same organization at
  close to the same time** — both call the same `run_dispatch_cycle`
  entrypoint; acceptable to let both run (worst case, one finds nothing left
  to do). No de-duplication needed for v1.

## Testing strategy

- Vercel Function / trigger handler: unit tests using the existing
  `sqlite_session` fixture pattern, mocking the webhook payload — assert it
  calls `run_dispatch_cycle` with the correct `organization_id`, and covers
  both the covered-load path (transitions the `Assignment` written by
  `run_dispatch_cycle` from `TENTATIVE` to `COMMITTED`, `created_by='SOLVER'`,
  sends email) and the uncovered-load path (`DispatchDecision` rows record
  the reason as today, no `Assignment` transition, no email).
- Cross-tenant tests for every new piece, consistent with the rest of the
  codebase: the trigger handler, the backlog sweep, and the override write
  path each get an "org A's event never touches org B's data" test.
- Backlog sweep: test that it only re-runs organizations with an outstanding
  exception, and that it uses `trigger_reason='backlog_sweep'`.
- Override write path: test that overriding writes a *new* `Assignment` with
  `created_by='DISPATCHER:{user_id}'` and `state='COMMITTED'`, that the
  agent's original `Assignment` for that load transitions to
  `state='SUPERSEDED'`, and that the ranked-alternatives query only returns
  `feasible=True` decisions from the correct `run_id`.
- Next.js/UI: component-level tests for the override panel (correct
  alternatives shown, reason field optional, confirm writes the right
  shape) rather than full e2e for v1.
- Manual verification once built: insert a real load against Supabase,
  confirm the webhook fires the Vercel Function, an email arrives, and the
  UI reflects the assignment live via Realtime — the equivalent of the
  shadow-mode gate demos every prior milestone got.

## Open questions

Resolved by the user on 2026-08-29, before plan-writing began:

- **Driver-availability triggering: RESOLVED — periodic backlog sweep, not a
  new DB event.** Driver availability is computed live from HOS clocks, not
  a column change, so it isn't naturally webhook-triggerable the way a new
  load is. Rather than adding HOS-layer trigger complexity, a low-frequency
  scheduled sweep re-runs the cycle only for organizations with outstanding
  exceptions. Revisit if sweep latency becomes a real complaint.
- **Assignment logic: RESOLVED — reuse the existing cost-based solver as-is.**
  "Shortest distance" in the original request was describing the concept in
  plain language, not a request to bypass the cost model.
- **Live vs. shadow: RESOLVED — agent assigns live by default**, not
  recommend-then-promote. The UI's job is oversight and override, not
  approval-before-action.
- **Auth scope: RESOLVED — minimal auth now**, not deferred entirely. Bare
  email/password via Supabase Auth, scoped to `organization_id`; full
  accounts/auth (invites, roles, billing) stays separate future work.
- **Driver notification: RESOLVED — simple email, in scope for this
  sub-project.** Not deferred, not a full driver portal.
- **Override data model: RESOLVED — new `Assignment` row per override**
  (`state=COMMITTED`, `created_by='DISPATCHER:{user_id}'`), agent's prior
  `Assignment` transitions to a new `SUPERSEDED` state, not an in-place
  update. Corrected during planning (2026-08-29, approved) from the
  originally-specced `dispatch_decisions.source`/`overrides_decision_id`
  columns: the codebase already has an `assignments` table purpose-built for
  this exact "who committed this, and when" distinction (`created_by`'s
  existing docstring literally says `"SOLVER"` or `"DISPATCHER:{id}"`), and
  `dispatch_decisions` is documented as the solver's evaluated-pairs audit
  log, not the operational record — reusing it as the live/override record
  would have fought its own schema intent.

Still open, not resolved by this spec:

- Exact `drivers.email` sourcing/validation (format checking, uniqueness) —
  implementation-time detail.
- Nav structure and the driver/load list screens beyond the dashboard and
  override panel — not visually validated, normal implementation-time
  design following the patterns already set.

## Definition of done for this sub-project

- Migration applies cleanly (up and down) with the new columns
  (`drivers.email`, `dispatch_runs.trigger_reason`, `assignments.override_reason`)
  and the new `assignments.state = 'SUPERSEDED'` check-constraint value.
- Postgres trigger + Supabase webhook fire on new-load INSERT and reach the
  Vercel Function.
- The Vercel Function runs a live dispatch cycle end-to-end: for a covered
  load, transitions its `Assignment` from `TENTATIVE` to `COMMITTED`
  (`created_by='SOLVER'`) and sends a real email; for an uncovered load, the
  existing `DispatchDecision` rows record why and no email is sent — that
  load surfaces as an exception until resolved.
- The backlog sweep runs on a schedule and only touches organizations with
  outstanding exceptions.
- Next.js UI: split-view dashboard (exceptions panel + live feed) reflects
  data live via Supabase Realtime; override side panel shows agent
  reasoning + ranked alternatives + optional reason, and commits a new
  `Assignment` (`created_by='DISPATCHER:{user_id}'`) while superseding the
  agent's prior one, correctly.
- Minimal Supabase Auth gates the UI per `organization_id`.
- All tests in the Testing Strategy section above exist and pass, including
  cross-tenant isolation tests for every new piece.
- Full existing test suite still passes.
- `docs/DECISIONS.md` gets a new section recording this sub-project,
  consistent with how every prior milestone and the multi-tenancy pivot were
  logged.
