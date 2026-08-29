"use client";

import { useEffect, useState } from "react";
import { createClient } from "@/lib/supabase/client";
import type { Assignment } from "@/lib/types";
import { OverridePanel } from "./OverridePanel";

export function LiveFeed({ initialAssignments }: { initialAssignments: Assignment[] }) {
  const [assignments, setAssignments] = useState(initialAssignments);
  const [overridingLoadId, setOverridingLoadId] = useState<number | null>(null);

  useEffect(() => {
    const supabase = createClient();
    const channel = supabase
      .channel("assignments-feed")
      .on("postgres_changes", { event: "*", schema: "public", table: "assignments" }, () => {
        supabase
          .from("assignments")
          .select("*")
          .in("state", ["COMMITTED", "SUPERSEDED"])
          .order("committed_at", { ascending: false })
          .limit(50)
          .then(({ data }) => setAssignments(data ?? []));
      })
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  return (
    <section>
      <h2>Live feed</h2>
      <ul style={{ listStyle: "none", padding: 0 }}>
        {assignments.map((assignment) => (
          <li key={assignment.id} style={{ padding: "8px 0", borderBottom: "1px solid #eee" }}>
            Load {assignment.load_id} → power unit {assignment.power_unit_id} ({assignment.created_by})
            {assignment.state === "COMMITTED" && (
              <button onClick={() => setOverridingLoadId(assignment.load_id)} style={{ marginLeft: 12 }}>
                Override
              </button>
            )}
          </li>
        ))}
      </ul>
      {overridingLoadId !== null && (
        <OverridePanel loadId={overridingLoadId} onClose={() => setOverridingLoadId(null)} />
      )}
    </section>
  );
}
