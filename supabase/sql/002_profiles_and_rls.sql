-- Run via the Supabase SQL editor or `supabase db push` against your
-- project, AFTER `alembic upgrade head` has created organizations/drivers/
-- etc. Not an Alembic migration: profiles.id references auth.users, a
-- Supabase-managed table the core `dispatch` package has no business
-- knowing about (see this file's plan task for the full rationale).

create table public.profiles (
    id uuid primary key references auth.users(id) on delete cascade,
    organization_id bigint not null references public.organizations(id),
    created_at timestamptz not null default now()
);

alter table public.profiles enable row level security;

-- A user can read their own profile row (needed so the Next.js app can
-- resolve its own organization_id after login).
create policy "profiles_select_own"
    on public.profiles for select
    using (id = auth.uid());

-- Every tenant-owned table the dispatcher UI reads from directly (writes
-- all go through the Vercel Python Functions under api/ — see Task 10-12's
-- rationale) gets one SELECT policy: only rows whose organization_id
-- matches the caller's own profiles.organization_id.
--
-- Correction (final-review finding I6): the write paths under api/ do NOT
-- use a service-role key. They connect via a plain DATABASE_URL SQLAlchemy
-- connection (dispatch.db.base.SessionLocal) — the same connection string
-- Alembic, the seed scripts, shadow/runner.py, and now the live agent all
-- use. Whether RLS is bypassed for those writes depends entirely on which
-- Postgres role that connection string authenticates as. Verify that role's
-- RLS behavior deliberately before ever enabling FORCE ROW LEVEL SECURITY,
-- or before granting a more-restricted role to that URL.
alter table public.assignments enable row level security;
create policy "assignments_select_own_org"
    on public.assignments for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.dispatch_decisions enable row level security;
create policy "dispatch_decisions_select_own_org"
    on public.dispatch_decisions for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.dispatch_runs enable row level security;
create policy "dispatch_runs_select_own_org"
    on public.dispatch_runs for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.loads enable row level security;
create policy "loads_select_own_org"
    on public.loads for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.drivers enable row level security;
create policy "drivers_select_own_org"
    on public.drivers for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.power_units enable row level security;
create policy "power_units_select_own_org"
    on public.power_units for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

-- Realtime postgres_changes only delivers events for tables added to the
-- supabase_realtime publication — without this, the dashboard's Realtime
-- subscriptions (web/app/dashboard/LiveFeed.tsx, ExceptionsPanel.tsx) never
-- fire and the UI silently falls back to its static initial snapshot (see
-- final-review finding I1). dispatch_decisions is deliberately excluded:
-- it fires one row per evaluated (load, power_unit) pair, hundreds+ per
-- run, so ExceptionsPanel subscribes to dispatch_runs instead (one event
-- per run) and re-fetches from there — see finding I3. Default replica
-- identity (primary key only) is sufficient here: every subscriber refetches
-- fresh rows via a normal select rather than relying on the payload's
-- old/new column values, so `replica identity full` isn't needed.
alter publication supabase_realtime add table public.loads, public.assignments, public.dispatch_runs;
