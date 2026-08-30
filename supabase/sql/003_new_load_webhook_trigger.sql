-- Run via the Supabase SQL editor after api/dispatch_agent.py (Task 10) is
-- deployed and you have its production URL. Requires the `pg_net` extension
-- (enabled by default on Supabase projects) for the async HTTP call from a
-- trigger. Replace <DISPATCH_AGENT_URL> below with the real deployed URL,
-- e.g. https://<your-python-project>.vercel.app/api/dispatch_agent — this
-- is a per-environment value, not something to hardcode in this repo.
-- Also replace <DISPATCH_WEBHOOK_SECRET> with the same value set as
-- DISPATCH_WEBHOOK_SECRET on the api/ Vercel project's env vars —
-- api/dispatch_agent.py is internet-reachable and state-mutating, and
-- rejects every request (401) unless this Authorization header matches.
-- Generate a random per-environment secret; do not reuse across environments.
--
-- Note: Alternatively, this can be configured through the Supabase dashboard's
-- Database > Webhooks UI (Table: `loads`, Event: `Insert`, target: the same URL,
-- with an Authorization: Bearer <DISPATCH_WEBHOOK_SECRET> header added under
-- the webhook's HTTP Headers section) instead of hand-written SQL — both
-- produce the same underlying trigger; this script exists so the setup is
-- reproducible/reviewable in version control rather than only living in
-- dashboard clicks.
--
-- Note (final-review finding I7): the WHEN clause below scopes the trigger
-- to new.status = 'NEW' — every seeded/newly-inserted load defaults to NEW
-- today, so this doesn't change current semantics, but it makes the
-- trigger's intent explicit and future-proofs against any insert path that
-- might insert a load with a different initial status. It is NOT a bulk-
-- import gate: a WHEN clause can't distinguish "one seed call inserting 500
-- rows" from "500 individual real loads" (src/dispatch/seed/generate.py
-- would still fire one webhook + one full dispatch cycle per seeded load).
-- If bulk-import volume ever becomes a real concern, disable this trigger
-- for the duration of the import instead of relying on WHEN alone.

create extension if not exists pg_net;

create or replace function public.notify_dispatch_agent_of_new_load()
returns trigger
language plpgsql
security definer
as $$
begin
  perform net.http_post(
    url := '<DISPATCH_AGENT_URL>',
    body := jsonb_build_object('record', jsonb_build_object('id', new.id, 'organization_id', new.organization_id)),
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'Authorization', 'Bearer <DISPATCH_WEBHOOK_SECRET>'
    )
  );
  return new;
end;
$$;

create trigger on_new_load_notify_dispatch_agent
  after insert on public.loads
  for each row
  when (new.status = 'NEW')
  execute function public.notify_dispatch_agent_of_new_load();
