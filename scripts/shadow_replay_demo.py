"""Milestone 5 gate: replay a seeded week and produce the disagreement
report. Seed a week first with the DEFAULT 60-unit fleet (not the 150-unit
performance-benchmark config):

    python -m dispatch.seed.generate --days 7 --loads-per-day 150
    python scripts/shadow_replay_demo.py

There's no real historical dispatcher data to import for a freshly seeded
synthetic week, so this generates a small synthetic overrides CSV from the
replay's own results (a handful of runs where the solver covered a load, with
a fabricated "human picked a different truck" override) purely to exercise
the ingest path and produce a real report — exactly what the ingest path is
for once real dispatcher data exists.
"""
import csv
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from dispatch.db.base import SessionLocal
from dispatch.db.models.audit import DispatchDecision
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.metrics import build_run_metrics
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.replay import replay_week
from dispatch.shadow.report import build_disagreement_report

N_SYNTHETIC_OVERRIDES = 5


def make_synthetic_overrides_csv(session, run_id: int, path: Path) -> int:
    """Picks a few chosen decisions from this run and fabricates a human
    override pointing at a different (also-feasible) unit for the same
    load, if one exists — enough to exercise the report end to end."""
    chosen = session.query(DispatchDecision).filter_by(run_id=run_id, chosen=True).limit(N_SYNTHETIC_OVERRIDES).all()
    rows = []
    for decision in chosen:
        alternative = (
            session.query(DispatchDecision)
            .filter_by(run_id=run_id, load_id=decision.load_id, feasible=True)
            .filter(DispatchDecision.power_unit_id != decision.power_unit_id)
            .first()
        )
        if alternative is not None:
            rows.append(
                {
                    "run_id": run_id, "load_id": decision.load_id,
                    "solver_unit_id": decision.power_unit_id, "human_unit_id": alternative.power_unit_id,
                    "reason_code": "CUSTOMER_PREFERENCE", "notes": "synthetic demo override",
                }
            )
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["run_id", "load_id", "solver_unit_id", "human_unit_id", "reason_code", "notes"])
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main() -> None:
    route_provider = CachedRouteProvider(StubRouteProvider())
    now = datetime.now(timezone.utc)

    with SessionLocal() as session:
        results = replay_week(session, route_provider, start_day=now.date(), cycles_per_day=1)

        print(f"Replayed {len(results)} cycles (1/day for 7 days).")
        for r in results:
            m = build_run_metrics(session, r.run_id)
            empty_mile = f"{m.empty_mile_pct:.1%}" if m.empty_mile_pct is not None else "n/a"
            print(
                f"  run {r.run_id}: units={r.n_units} loads={r.n_loads} "
                f"covered={len(r.assignments)} coverage={m.coverage_rate:.1%} "
                f"empty_mile={empty_mile} solver_ms={m.solver_ms} "
                f"infeasibility={m.infeasibility_rate_by_reason}"
            )

        demo_run = next((r for r in results if r.assignments), results[0])
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "overrides.csv"
            n = make_synthetic_overrides_csv(session, demo_run.run_id, csv_path)
            if n == 0:
                print("\nNo alternative feasible unit existed for any chosen load in this run — "
                      "no synthetic override to demonstrate. Try a larger seed.")
                return
            imported = import_overrides_csv(session, str(csv_path), now)
            print(f"\nImported {imported} synthetic dispatcher override(s) for run {demo_run.run_id}.")

            report = build_disagreement_report(session, demo_run.run_id)
            print(f"\nDisagreement report for run {demo_run.run_id}:")
            for row in report:
                delta = f"${row.dollar_delta_cents / 100:,.2f}" if row.dollar_delta_cents is not None else "n/a"
                print(
                    f"  load {row.load_id}: solver={row.solver_unit_id} human={row.human_unit_id} "
                    f"delta={delta} reason={row.solver_reason!r}"
                )


if __name__ == "__main__":
    main()
