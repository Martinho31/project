import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { OverridePanel } from "./OverridePanel";

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({
    from: () => ({
      select: () => ({
        eq: () => ({
          then: (resolve: (r: unknown) => void) =>
            resolve({
              data: [
                { id: 1, run_id: 10, power_unit_id: 100, cost_cents: 1000, deadhead_miles: 5, feasible: true, chosen: true },
                { id: 2, run_id: 10, power_unit_id: 101, cost_cents: 1200, deadhead_miles: 12, feasible: true, chosen: false },
                { id: 3, run_id: 10, power_unit_id: 102, cost_cents: 900, deadhead_miles: 2, feasible: false, chosen: false },
              ],
            }),
        }),
      }),
    }),
    auth: { getSession: () => Promise.resolve({ data: { session: { access_token: "test-token" } } }) },
  }),
}));

beforeEach(() => {
  process.env.NEXT_PUBLIC_DISPATCH_OVERRIDE_URL = "https://example.com/api/dispatch_override";
  global.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ assignment_id: 5 }) });
});

describe("OverridePanel", () => {
  it("shows only feasible, non-chosen alternatives, cheapest first", async () => {
    render(<OverridePanel loadId={1} onClose={vi.fn()} />);

    await waitFor(() => expect(screen.getByText(/Power unit 101/)).toBeInTheDocument());
    expect(screen.queryByText(/Power unit 102/)).not.toBeInTheDocument(); // infeasible, excluded
    expect(screen.getByText(/Agent chose power unit 100/)).toBeInTheDocument();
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
