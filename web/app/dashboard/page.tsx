import { createClient } from "@/lib/supabase/server";
import { ExceptionsPanel } from "./ExceptionsPanel";
import { LiveFeed } from "./LiveFeed";

export default async function DashboardPage() {
  const supabase = await createClient();

  const [{ data: exceptions }, { data: decidedLoadIds }, { data: assignments }] = await Promise.all([
    supabase.from("loads").select("*").eq("status", "NEW").order("created_at", { ascending: false }),
    // Loads a run has actually considered (has >=1 dispatch_decisions row) —
    // a NEW load NOT in this set has never been evaluated at all, which
    // means the trigger/webhook/function chain likely failed for it (the
    // spec's "Function raises/times out before commit" error case), not
    // that the solver genuinely found no feasible driver. The panel tells
    // these apart (see ExceptionsPanel's `hasRun` prop) rather than showing
    // every NEW load identically.
    supabase.from("dispatch_decisions").select("load_id"),
    supabase
      .from("assignments")
      .select("*")
      .in("state", ["COMMITTED", "SUPERSEDED"])
      .order("committed_at", { ascending: false })
      .limit(50),
  ]);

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
