"use client";

import { useEffect, useState } from "react";
import { createClient } from "@/lib/supabase/client";
import type { Load } from "@/lib/types";
import { OverridePanel } from "./OverridePanel";

const STALE_MINUTES = 10; // matches api/dispatch_sweep.py's 5-minute cron — two missed sweeps

export function ExceptionsPanel({
  initialExceptions,
  initialEvaluatedLoadIds,
}: {
  initialExceptions: Load[];
  initialEvaluatedLoadIds: number[];
}) {
  const [exceptions, setExceptions] = useState(initialExceptions);
  const [evaluatedLoadIds, setEvaluatedLoadIds] = useState(new Set(initialEvaluatedLoadIds));
  const [overridingLoadId, setOverridingLoadId] = useState<number | null>(null);

  useEffect(() => {
    const supabase = createClient();
    // Bounded on purpose: dispatch_decisions can have hundreds+ rows per
    // run, so we never query it unbounded (final-review finding I3). Get
    // the current NEW load ids first, then ask only whether *those specific*
    // loads have been evaluated at least once.
    const refetch = () => {
      supabase
        .from("loads")
        .select("*")
        .eq("status", "NEW")
        .order("created_at", { ascending: false })
        .then(({ data: loads }) => {
          setExceptions(loads ?? []);
          const loadIds = (loads ?? []).map((load) => load.id);
          if (loadIds.length === 0) {
            setEvaluatedLoadIds(new Set());
            return;
          }
          supabase
            .from("dispatch_decisions")
            .select("load_id")
            .in("load_id", loadIds)
            .then(({ data: decisions }) => {
              setEvaluatedLoadIds(new Set((decisions ?? []).map((row) => row.load_id)));
            });
        });
    };

    const channel = supabase
      .channel("loads-exceptions")
      .on("postgres_changes", { event: "*", schema: "public", table: "loads" }, refetch)
      // dispatch_runs, not dispatch_decisions: dispatch_decisions fires one
      // event per evaluated (load, power_unit) pair — hundreds+ per run —
      // while dispatch_runs fires once per run and is enough to know a new
      // evaluation happened (final-review finding I1+I3).
      .on("postgres_changes", { event: "*", schema: "public", table: "dispatch_runs" }, refetch)
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  return (
    <section style={{ border: "1px solid #e5484d", borderRadius: 8, padding: 16 }}>
      <h2>Needs you ({exceptions.length})</h2>
      {exceptions.length === 0 && <p>Nothing outstanding.</p>}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {exceptions.map((load) => {
          const neverEvaluated = !evaluatedLoadIds.has(load.id);
          const ageMinutes = (Date.now() - new Date(load.created_at).getTime()) / 60_000;
          const isStale = neverEvaluated && ageMinutes > STALE_MINUTES;
          return (
            <li key={load.id} style={{ padding: "8px 0", borderBottom: "1px solid #eee" }}>
              {load.reference_number}:{" "}
              {isStale
                ? "no dispatch run yet — may indicate a failed trigger, check api/dispatch_agent.py logs"
                : neverEvaluated
                ? "waiting for the next run"
                : "no feasible driver"}
              <button onClick={() => setOverridingLoadId(load.id)} style={{ marginLeft: 12 }}>
                Resolve
              </button>
            </li>
          );
        })}
      </ul>
      {overridingLoadId !== null && (
        <OverridePanel loadId={overridingLoadId} onClose={() => setOverridingLoadId(null)} />
      )}
    </section>
  );
}
