export type Assignment = {
  id: number;
  load_id: number;
  power_unit_id: number;
  state: "TENTATIVE" | "OFFERED" | "COMMITTED" | "EN_ROUTE" | "COMPLETED" | "CANCELLED" | "SUPERSEDED";
  planned_cost_cents: number;
  created_by: string;
  created_at: string;
  committed_at: string | null;
  override_reason: string | null;
};

export type Load = {
  id: number;
  reference_number: string;
  status: "NEW" | "COVERED" | "IN_TRANSIT" | "DELIVERED" | "CANCELLED";
  revenue_cents: number;
  created_at: string;
};
