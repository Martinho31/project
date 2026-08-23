"""The min-cost flow matcher. Written first, per the build prompt: the
greedy-failure case is the canonical proof that batch assignment beats
per-load greedy matching (architecture §2)."""
from dispatch.solver.matching import solve_assignment


def test_the_greedy_failure_case_covers_both_loads_by_swapping_trucks():
    """Load A (dry van) and Load B (hazmat). Truck 7 is hazmat-endorsed,
    8 mi from A, 20 mi from B. Truck 12 is not endorsed, 30 mi from A (and
    structurally INELIGIBLE for B — that pair is simply absent, never
    priced). Greedy would give Truck 7 to A (closest) and leave B uncovered.
    The optimal answer is A->12, B->7, covering both."""
    pair_costs = {
        (7, "A"): 800,  # cents, roughly proportional to the 8 mi deadhead
        (7, "B"): 2000,  # 20 mi
        (12, "A"): 3000,  # 30 mi
        # (12, "B") intentionally absent: hazmat load, non-endorsed driver — infeasible, not expensive
    }
    uncovered_cost = {"A": 200_000, "B": 250_000}

    result = solve_assignment(
        supply_ids=[7, 12], demand_ids=["A", "B"], pair_costs_cents=pair_costs, uncovered_cost_cents=uncovered_cost
    )

    assert result.assignments == {"A": 12, "B": 7}
    assert result.uncovered_demand_ids == []
    assert result.idle_supply_ids == []


def test_a_load_with_no_feasible_truck_is_left_uncovered_not_matched_by_accident():
    """Infeasible pairs never appear in the flow graph — this test has no
    arc at all for the only truck, so the load must come back uncovered,
    never silently matched."""
    result = solve_assignment(
        supply_ids=[1], demand_ids=["A"], pair_costs_cents={}, uncovered_cost_cents={"A": 100_000}
    )

    assert result.assignments == {}
    assert result.uncovered_demand_ids == ["A"]
    assert result.idle_supply_ids == [1]
    assert result.total_cost_cents == 100_000


def test_a_load_is_left_uncovered_when_every_feasible_truck_costs_more_than_brokering_it_out():
    """The solver must genuinely compare covering vs. not — not always grab
    the cheapest feasible truck regardless of the uncovered price."""
    result = solve_assignment(
        supply_ids=[1], demand_ids=["A"],
        pair_costs_cents={(1, "A"): 500_000},  # a very expensive truck (e.g. needs a 34h restart)
        uncovered_cost_cents={"A": 50_000},  # brokering it out is far cheaper
    )

    assert result.assignments == {}
    assert result.uncovered_demand_ids == ["A"]
    assert result.idle_supply_ids == [1]
    assert result.total_cost_cents == 50_000


def test_a_truck_stays_idle_when_no_load_is_worth_taking():
    result = solve_assignment(
        supply_ids=[1, 2], demand_ids=["A"],
        pair_costs_cents={(1, "A"): 100, (2, "A"): 90},
        uncovered_cost_cents={"A": 200_000},
    )

    assert result.assignments == {"A": 2}  # the cheaper of the two feasible trucks
    assert result.idle_supply_ids == [1]
    assert result.uncovered_demand_ids == []


def test_solve_assignment_is_deterministic_for_identical_inputs():
    supply_ids, demand_ids = [7, 12], ["A", "B"]
    pair_costs = {(7, "A"): 800, (7, "B"): 2000, (12, "A"): 3000}
    uncovered_cost = {"A": 200_000, "B": 250_000}

    result_a = solve_assignment(supply_ids, demand_ids, pair_costs, uncovered_cost)
    result_b = solve_assignment(supply_ids, demand_ids, pair_costs, uncovered_cost)

    assert result_a == result_b
