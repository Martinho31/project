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
-- all go through the Vercel Python Functions under api/, which use the
-- service-role key and bypass RLS — see Task 10-12's rationale) gets one
-- SELECT policy: only rows whose organization_id matches the caller's own
-- profiles.organization_id.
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
