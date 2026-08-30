import { createClient } from "@/lib/supabase/server";
import { ExceptionsPanel } from "./ExceptionsPanel";
import { LiveFeed } from "./LiveFeed";

export default async function DashboardPage() {
  const supabase = await createClient();

  const [{ data: exceptions }, { data: assignments }] = await Promise.all([
    supabase.from("loads").select("*").eq("status", "NEW").order("created_at", { ascending: false }),
    supabase
      .from("assignments")
      .select("*")
      .in("state", ["COMMITTED", "SUPERSEDED"])
      .order("committed_at", { ascending: false })
      .limit(50),
  ]);

  // Loads a run has actually considered (has >=1 dispatch_decisions row) —
  // a NEW load NOT in this set has never been evaluated at all, which
  // means the trigger/webhook/function chain likely failed for it (the
  // spec's "Function raises/times out before commit" error case), not
  // that the solver genuinely found no feasible driver. The panel tells
  // these apart (see ExceptionsPanel's `hasRun` prop) rather than showing
  // every NEW load identically. Bounded to just the current exceptions'
  // load ids rather than querying dispatch_decisions unbounded (final-review
  // finding I3 — dispatch_decisions can have hundreds+ rows per run).
  const exceptionLoadIds = (exceptions ?? []).map((load) => load.id);
  const { data: decidedLoadIds } =
    exceptionLoadIds.length > 0
      ? await supabase.from("dispatch_decisions").select("load_id").in("load_id", exceptionLoadIds)
      : { data: [] };

  const evaluatedLoadIds = new Set((decidedLoadIds ?? []).map((row) => row.load_id));

  return (
    <main style={{ display: "grid", gridTemplateColumns: "320px 1fr", gap: 24, padding: 24 }}>
      <ExceptionsPanel
        initialExceptions={exceptions ?? []}
        initialEvaluatedLoadIds={Array.from(evaluatedLoadIds)}
      />
      <LiveFeed initialAssignments={assignments ?? []} />
    </main>
  );
}
