import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { OverridePanel } from "./OverridePanel";

type DecisionFixtureRow = {
  id: number;
  run_id: number;
  power_unit_id: number;
  cost_cents: number;
  deadhead_miles: number | null;
  feasible: boolean;
  chosen: boolean;
  load_id?: number;
};

const DEFAULT_ROWS: DecisionFixtureRow[] = [
  { id: 1, run_id: 10, power_unit_id: 100, cost_cents: 1000, deadhead_miles: 5, feasible: true, chosen: true, load_id: 1 },
  { id: 2, run_id: 10, power_unit_id: 101, cost_cents: 1200, deadhead_miles: 12, feasible: true, chosen: false, load_id: 1 },
  { id: 3, run_id: 10, power_unit_id: 102, cost_cents: 900, deadhead_miles: 2, feasible: false, chosen: false, load_id: 1 },
];

// state.rows is mutable per-test (set, then restored in afterEach) so a
// single test can exercise a different fixture (e.g. an older run's
// decisions) without a second vi.mock. vi.hoisted keeps this reachable from
// inside the hoisted vi.mock factory below.
const { state } = vi.hoisted(() => ({ state: { rows: [] as DecisionFixtureRow[] } }));

// A minimal fake query builder that mirrors the two-step, chained-filter
// query OverridePanel.tsx now makes (chosen=true lookup, then run_id-scoped
// alternatives lookup) rather than the single flat query the old mock
// modeled — see final-review finding I2. Every chain method returns the
// same builder; filters/order/limit are recorded and applied in `.then()`.
function makeSupabaseClient() {
  const rows = state.rows;
  return {
    from: () => {
      const filters: Record<string, unknown> = {};
      let orderCol: string | null = null;
      let orderAscending = true;
      let limitN: number | null = null;
      const builder = {
        select: () => builder,
        eq: (col: string, val: unknown) => {
          filters[col] = val;
          return builder;
        },
        order: (col: string, opts?: { ascending?: boolean }) => {
          orderCol = col;
          orderAscending = opts?.ascending ?? true;
          return builder;
        },
        limit: (n: number) => {
          limitN = n;
          return builder;
        },
        then: (resolve: (r: unknown) => void) => {
          let result = rows.filter((row) =>
            Object.entries(filters).every(([key, value]) => (row as Record<string, unknown>)[key] === value)
          );
          if (orderCol) {
            const col = orderCol;
            result = [...result].sort((a, b) => {
              const diff = (a as Record<string, number>)[col] - (b as Record<string, number>)[col];
              return orderAscending ? diff : -diff;
            });
          }
          if (limitN != null) {
            result = result.slice(0, limitN);
          }
          resolve({ data: result });
        },
      };
      return builder;
    },
    auth: { getSession: () => Promise.resolve({ data: { session: { access_token: "test-token" } } }) },
  };
}

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => makeSupabaseClient(),
}));

beforeEach(() => {
  state.rows = DEFAULT_ROWS;
  process.env.NEXT_PUBLIC_DISPATCH_OVERRIDE_URL = "https://example.com/api/dispatch_override";
  global.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ assignment_id: 5 }) });
});

afterEach(() => {
  state.rows = DEFAULT_ROWS;
});

describe("OverridePanel", () => {
  it("shows only feasible, non-chosen alternatives, cheapest first", async () => {
    render(<OverridePanel loadId={1} onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getByText(/Power unit 101/)).toBeInTheDocument());
    expect(screen.queryByText(/Power unit 102/)).not.toBeInTheDocument(); // infeasible, excluded
    expect(screen.getByText(/Agent chose power unit 100/)).toBeInTheDocument();
  });

  it("scopes alternatives to the load's current run, excluding an older run's decisions", async () => {
    state.rows = [
      ...DEFAULT_ROWS,
      // An older run's cheaper, feasible, non-chosen decision for the same
      // load — costed under a different, stale HOS clock/position. Must NOT
      // appear alongside the current run's alternatives (final-review
      // finding I2).
      { id: 4, run_id: 9, power_unit_id: 103, cost_cents: 500, deadhead_miles: 1, feasible: true, chosen: false, load_id: 1 },
    ];

    render(<OverridePanel loadId={1} onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getByText(/Power unit 101/)).toBeInTheDocument());
    expect(screen.queryByText(/Power unit 103/)).not.toBeInTheDocument();
  });

  it("shows a fallback message instead of crashing when the load has no chosen decision (an exception)", async () => {
    state.rows = [];

    render(<OverridePanel loadId={1} onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getByText("No feasible driver found for this load.")).toBeInTheDocument());
    expect(screen.queryByText(/Agent chose power unit/)).not.toBeInTheDocument();
  });

  it("submits an override with the optional reason and calls onClose on success", async () => {
    const onClose = vi.fn();
    render(<OverridePanel loadId={1} onClose={onClose} />);
    await waitFor(() => screen.getByText(/Power unit 101/));

    fireEvent.change(screen.getByLabelText(/Reason for override/), { target: { value: "closer driver" } });
    fireEvent.click(screen.getAllByText("Assign")[0]);

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    const [, requestInit] = (global.fetch as ReturnType<typeof vi.fn>).mock.calls[0];
    const body = JSON.parse(requestInit.body as string);
    expect(body).toMatchObject({ run_id: 10, load_id: 1, decision_id: 2, reason: "closer driver" });
    expect(requestInit.headers).toMatchObject({ Authorization: "Bearer test-token" });
  });

  it("submits an override with no reason when the field is left blank", async () => {
    render(<OverridePanel loadId={1} onClose={vi.fn()} />);
    await waitFor(() => screen.getByText(/Power unit 101/));

    fireEvent.click(screen.getAllByText("Assign")[0]);

    await waitFor(() => expect(global.fetch).toHaveBeenCalled());
    const [, requestInit] = (global.fetch as ReturnType<typeof vi.fn>).mock.calls[0];
    const body = JSON.parse(requestInit.body as string);
    expect(body.reason).toBeUndefined();
  });

  it("shows the server's error message and does not close on a failed override", async () => {
    global.fetch = vi.fn().mockResolvedValue({ ok: false, json: () => Promise.resolve({ error: "decision is not feasible" }) });
    const onClose = vi.fn();
    render(<OverridePanel loadId={1} onClose={onClose} />);
    await waitFor(() => screen.getByText(/Power unit 101/));

    fireEvent.click(screen.getAllByText("Assign")[0]);

    await waitFor(() => expect(screen.getByText("decision is not feasible")).toBeInTheDocument());
    expect(onClose).not.toHaveBeenCalled();
  });

  it("shows a network error and re-enables the button when fetch rejects", async () => {
    global.fetch = vi.fn().mockRejectedValue(new Error("network error"));
    const onClose = vi.fn();
    render(<OverridePanel loadId={1} onClose={onClose} />);
    await waitFor(() => screen.getByText(/Power unit 101/));

    const assignButton = screen.getAllByText("Assign")[0];
    fireEvent.click(assignButton);

    await waitFor(() => expect(screen.getByText("Network error — try again")).toBeInTheDocument());
    expect(onClose).not.toHaveBeenCalled();
    expect(assignButton).not.toBeDisabled();
  });
});
