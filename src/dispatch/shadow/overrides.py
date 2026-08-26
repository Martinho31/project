"""dispatcher_overrides ingest (Milestone 5): CSV import for now — the UI
comes later, per the build prompt. Expected columns: run_id, load_id,
solver_unit_id, human_unit_id, reason_code, notes. solver_unit_id/human_unit_id
may be blank (a load newly covered, or one the human left uncovered).

organization_id is a CLI/caller argument, not a CSV column — a CSV file is
inherently one tenant's data (multi-tenancy design spec), and this keeps the
CSV format unchanged for whoever produces it.
"""
import csv
from datetime import datetime

from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatcherOverride


def _parse_optional_int(value: str | None) -> int | None:
    return int(value) if value not in (None, "") else None


def import_overrides_csv(session: Session, organization_id: int, csv_path: str, now: datetime) -> int:
    count = 0
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            session.add(
                DispatcherOverride(
                    organization_id=organization_id,
                    run_id=int(row["run_id"]),
                    load_id=int(row["load_id"]),
                    solver_unit_id=_parse_optional_int(row.get("solver_unit_id")),
                    human_unit_id=_parse_optional_int(row.get("human_unit_id")),
                    reason_code=row.get("reason_code") or None,
                    notes=row.get("notes") or None,
                    created_at=now,
                )
            )
            count += 1
    session.commit()
    return count
