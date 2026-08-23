"""Min-cost flow matching (architecture §6.1). Batch, never greedy: every
pairing is decided together by a single solve, with "leave uncovered" and
"leave idle" as real, priced options — never a per-load loop that assigns
inside the loop (invariant 2).

Formulation: rather than padding the graph with phantom trucks/loads to make
it square (the textbook approach for the architecture's Ø-row/Ø-column
matrix), this uses an equivalent and simpler reformulation. Every load's
uncovered cost is paid by default (the "baseline"); a feasible (truck, load)
arc's cost is the REAL pair cost minus that load's uncovered cost — negative
when actually covering the load is cheaper than paying to broker it out,
positive when it's not. Minimizing total flow cost is then exactly
equivalent to minimizing (baseline + sum of chosen arcs), and OR-Tools
handles negative arc costs natively since this graph is a DAG (source ->
supply -> demand -> sink, or supply -> sink directly) with no cycles.
"""
from dataclasses import dataclass
from typing import Hashable

from ortools.graph.python import min_cost_flow


@dataclass(frozen=True)
class AssignmentResult:
    assignments: dict[Hashable, Hashable]  # demand_id -> supply_id, only for covered loads
    idle_supply_ids: list[Hashable]
    uncovered_demand_ids: list[Hashable]
    total_cost_cents: int


def solve_assignment(
    supply_ids: list[Hashable],
    demand_ids: list[Hashable],
    pair_costs_cents: dict[tuple[Hashable, Hashable], int],
    uncovered_cost_cents: dict[Hashable, int],
) -> AssignmentResult:
    baseline_cost = sum(uncovered_cost_cents[d] for d in demand_ids)

    if not supply_ids:
        return AssignmentResult(assignments={}, idle_supply_ids=[], uncovered_demand_ids=list(demand_ids), total_cost_cents=baseline_cost)

    smcf = min_cost_flow.SimpleMinCostFlow()

    source = 0
    supply_nodes = {sid: i + 1 for i, sid in enumerate(supply_ids)}
    demand_nodes = {did: i + 1 + len(supply_ids) for i, did in enumerate(demand_ids)}
    sink = 1 + len(supply_ids) + len(demand_ids)

    for sid, node in supply_nodes.items():
        smcf.add_arc_with_capacity_and_unit_cost(source, node, 1, 0)
        smcf.add_arc_with_capacity_and_unit_cost(node, sink, 1, 0)  # idle option

    for did, node in demand_nodes.items():
        smcf.add_arc_with_capacity_and_unit_cost(node, sink, 1, 0)

    pair_arc_index: dict[tuple[Hashable, Hashable], int] = {}
    for (sid, did), cost in pair_costs_cents.items():
        effective_cost = cost - uncovered_cost_cents[did]
        arc = smcf.add_arc_with_capacity_and_unit_cost(supply_nodes[sid], demand_nodes[did], 1, effective_cost)
        pair_arc_index[(sid, did)] = arc

    smcf.set_node_supply(source, len(supply_ids))
    smcf.set_node_supply(sink, -len(supply_ids))

    status = smcf.solve()
    if status != smcf.OPTIMAL:
        raise RuntimeError(f"min-cost flow solve did not find an optimal solution: status={status}")

    assignments: dict[Hashable, Hashable] = {}
    for (sid, did), arc in pair_arc_index.items():
        if smcf.flow(arc) > 0:
            assignments[did] = sid

    assigned_supply = set(assignments.values())
    assigned_demand = set(assignments.keys())
    idle_supply_ids = [sid for sid in supply_ids if sid not in assigned_supply]
    uncovered_demand_ids = [did for did in demand_ids if did not in assigned_demand]

    total_cost_cents = baseline_cost + smcf.optimal_cost()

    return AssignmentResult(
        assignments=assignments,
        idle_supply_ids=idle_supply_ids,
        uncovered_demand_ids=uncovered_demand_ids,
        total_cost_cents=total_cost_cents,
    )
