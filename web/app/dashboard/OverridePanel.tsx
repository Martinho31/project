"use client";

import { useEffect, useState } from "react";
import { createClient } from "@/lib/supabase/client";

type DecisionRow = {
  id: number;
  run_id: number;
  power_unit_id: number;
  cost_cents: number;
  deadhead_miles: number | null;
};

export function OverridePanel({ loadId, onClose }: { loadId: number; onClose: () => void }) {
  const [chosen, setChosen] = useState<DecisionRow | null>(null);
  const [alternatives, setAlternatives] = useState<DecisionRow[]>([]);
  const [reason, setReason] = useState("");
  const [submittingId, setSubmittingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const supabase = createClient();
    // Scoped to the load's CURRENT run, matching alternatives.py's own
    // scoping exactly (final-review finding I2). A load evaluated across
    // multiple runs (the normal backlog-sweep case) would otherwise show a
    // merged, potentially-stale list — costs computed under different HOS
    // clocks/positions from different points in time. First find the run
    // that produced the currently-live (chosen) assignment, then scope
    // alternatives to that same run_id. A load with no chosen decision at
    // all (an exception — by definition, no feasible pair) legitimately has
    // no run to scope to, so it shows no alternatives either.
    supabase
      .from("dispatch_decisions")
      .select("id, run_id, power_unit_id, cost_cents, deadhead_miles")
      .eq("load_id", loadId)
      .eq("chosen", true)
      .order("run_id", { ascending: false })
      .limit(1)
      .then(({ data }) => {
        const chosenRow = ((data ?? []) as DecisionRow[])[0] ?? null;
        setChosen(chosenRow);
        if (chosenRow === null) {
          setAlternatives([]);
          return;
        }

        supabase
          .from("dispatch_decisions")
          .select("id, run_id, power_unit_id, cost_cents, deadhead_miles")
          .eq("run_id", chosenRow.run_id)
          .eq("load_id", loadId)
          .eq("feasible", true)
          .eq("chosen", false)
          .order("cost_cents", { ascending: true })
          .then(({ data: altData }) => {
            setAlternatives((altData ?? []) as DecisionRow[]);
          });
      });
  }, [loadId]);

  async function handleAssign(decision: DecisionRow) {
    setSubmittingId(decision.id);
    setError(null);
    try {
      const supabase = createClient();
      const { data: { session } } = await supabase.auth.getSession();

      const response = await fetch(process.env.NEXT_PUBLIC_DISPATCH_OVERRIDE_URL!, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${session?.access_token}`,
        },
        body: JSON.stringify({
          run_id: decision.run_id,
          load_id: loadId,
          decision_id: decision.id,
          reason: reason || undefined,
        }),
      });

      if (!response.ok) {
        const body = await response.json();
        setError(body.error ?? "Override failed");
        return;
      }
      onClose();
    } catch {
      setError("Network error — try again");
    } finally {
      setSubmittingId(null);
    }
  }

  return (
    <aside style={{ border: "1px solid #ccc", borderRadius: 8, padding: 16, marginTop: 16 }}>
      <button onClick={onClose} style={{ float: "right" }}>×</button>
      <h3>Override load {loadId}</h3>
      {chosen ? (
        <p>
          Agent chose power unit {chosen.power_unit_id} — cost ${(chosen.cost_cents / 100).toFixed(2)}
          {chosen.deadhead_miles != null && `, ${chosen.deadhead_miles.toFixed(0)} empty miles`}
        </p>
      ) : (
        <p>No feasible driver found for this load.</p>
      )}
      <h4>Other feasible drivers</h4>
      {alternatives.length === 0 && <p>No other feasible drivers for this run.</p>}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {alternatives.map((alt) => (
          <li key={alt.id} style={{ padding: "6px 0" }}>
            Power unit {alt.power_unit_id} — ${(alt.cost_cents / 100).toFixed(2)}
            <button
              onClick={() => handleAssign(alt)}
              disabled={submittingId === alt.id}
              style={{ marginLeft: 8 }}
            >
              Assign
            </button>
          </li>
        ))}
      </ul>
      <label style={{ display: "block", marginTop: 12 }}>
        Reason for override (optional)
        <input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          style={{ display: "block", width: "100%" }}
        />
      </label>
      {error && <p style={{ color: "crimson" }}>{error}</p>}
    </aside>
  );
}
