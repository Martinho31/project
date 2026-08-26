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

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchRun, DispatcherOverride
from dispatch.db.models.loads import Load


def _parse_optional_int(value: str | None) -> int | None:
    return int(value) if value not in (None, "") else None


def import_overrides_csv(session: Session, organization_id: int, csv_path: str, now: datetime) -> int:
    """Imports dispatcher overrides from a CSV. Skips (does not raise on) any
    row whose run_id/load_id doesn't resolve to a row owned by
    organization_id — a CSV can claim any run_id/load_id values, and nothing
    upstream of this function checks they actually belong to the tenant doing
    the import, so this is the one place that stands between a CSV
    referencing another tenant's data and a DispatcherOverride row whose FKs
    point cross-tenant (Finding 3). One bad row doesn't fail the whole
    import — consistent with how blank optional fields are already tolerated
    below. Returns the count of rows actually imported (skipped rows are not
    counted)."""
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    referenced_run_ids = {int(row["run_id"]) for row in rows}
    referenced_load_ids = {int(row["load_id"]) for row in rows}
    valid_run_ids = set(
        session.scalars(
            select(DispatchRun.id).where(
                DispatchRun.organization_id == organization_id, DispatchRun.id.in_(referenced_run_ids)
            )
        )
    )
    valid_load_ids = set(
        session.scalars(
            select(Load.id).where(Load.organization_id == organization_id, Load.id.in_(referenced_load_ids))
        )
    )

    count = 0
    for row in rows:
        run_id = int(row["run_id"])
        load_id = int(row["load_id"])
        if run_id not in valid_run_ids or load_id not in valid_load_ids:
            continue
        session.add(
            DispatcherOverride(
                organization_id=organization_id,
                run_id=run_id,
                load_id=load_id,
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
