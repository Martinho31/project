# Multi-tenancy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add tenant isolation (`organization_id`) to every carrier-owned table and the service-layer functions that touch them, so multiple trucking companies' data can coexist in one database with zero cross-tenant leakage — with no UI, auth, or billing changes.

**Architecture:** Shared tables + `organization_id` column (not schema/DB-per-tenant). Every DB-touching function gains an explicit `organization_id: int` parameter, always the second positional parameter right after `session` — no ambient/thread-local "current tenant." `dispatch/cost/*`, `dispatch/hos/*`, `dispatch/routing/*` are untouched (pure, DB-free). Migration `0001` is edited in place per this project's established pre-release convention, not stacked.

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 (declarative `Mapped`/`mapped_column`), Alembic, pytest (SQLite in-memory fixture for unit tests), Postgres (hosted Supabase) for real migrations/scripts.

**Spec:** `docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`

## Global Constraints

- Every tenant-owned table gets a required `organization_id BIGINT NOT NULL REFERENCES organizations(id)` column, indexed. The one exception: `market_values` stays global (industry-wide KMA pricing, not carrier-specific).
- `organization_id` is always an explicit function parameter — never a thread-local/ambient global. By convention in this plan it is the **second positional parameter**, immediately after `session`, on every function this plan touches.
- Previously globally-unique columns become unique per tenant: `drivers.cdl_number`, `tractors.unit_number`, `trailers.unit_number`, `loads.reference_number` each move from `UNIQUE` to `UNIQUE(organization_id, <column>)`.
- `alembic/versions/0001_initial_schema.py` is edited in place, not stacked as a new migration — matches how every prior schema change in this project was handled (see `docs/DECISIONS.md`); the project is still pre-release, so there's no live data to preserve across the edit.
- `dispatch/cost/*`, `dispatch/hos/*`, `dispatch/routing/*` need **no changes** in this plan — pure, dependency-free, no DB access.
- `run_forever` iterates all tenants in one process, sequentially, one dispatch cycle per tenant per tick (resolved open question from the spec — per-tenant processes were explicitly deferred).
- `CostWeights` stays global, not per-tenant (resolved open question from the spec — YAGNI until a second real tenant needs different weights).
- The full test suite runs offline against SQLite via `tests/conftest.py`'s `sqlite_session` fixture in a few seconds; only `scripts/*_demo.py` and the Milestone 4 perf benchmark need real (Supabase) Postgres.

---

## Task 1: Organization model, schema migration, and tenant-scoped ORM models

**Files:**
- Create: `src/dispatch/db/models/tenancy.py`
- Modify: `src/dispatch/db/models/__init__.py`
- Modify: `src/dispatch/db/models/assets.py`
- Modify: `src/dispatch/db/models/hos.py`
- Modify: `src/dispatch/db/models/loads.py`
- Modify: `src/dispatch/db/models/assignments.py`
- Modify: `src/dispatch/db/models/audit.py`
- Modify: `src/dispatch/db/models/reference.py`
- Modify: `src/dispatch/db/models/telemetry.py`
- Modify: `alembic/versions/0001_initial_schema.py`
- Modify: `tests/conftest.py`
- Modify: `tests/test_models_roundtrip.py`
- Test: `tests/test_models_roundtrip.py`

**Interfaces:**
- Produces: `Organization` model (`id: int`, `name: str`, `created_at: datetime`) at `dispatch.db.models.tenancy.Organization`, re-exported from `dispatch.db.models`. Every other table in this task gains a plain `organization_id: int` attribute (FK to `organizations.id`). Two new pytest fixtures in `tests/conftest.py`: `make_organization(name: str) -> int` (factory) and `org_id: int` (single default tenant, built from the factory) — every later task's tests use these.
- Consumes: nothing (foundational task).

This task is schema/model infrastructure, not business logic — there's no pre-existing behavior to redden per column, so it's front-loaded (write every model + migration edit), then verified all at once via the round-trip test suite, including one new test proving the composite-uniqueness constraint actually replaced the old global one.

- [ ] **Step 1: Create the `Organization` model**

`src/dispatch/db/models/tenancy.py`:

```python
"""Tenant identity for the multi-tenant SaaS pivot (see
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md). Every other
tenant-owned table carries an organization_id FK into this table; only
market_values (industry-wide reference data) stays global.
"""
from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    created_at: Mapped[datetime]
```

- [ ] **Step 2: Register it in `db/models/__init__.py`**

Replace the full contents of `src/dispatch/db/models/__init__.py` with:

```python
"""Import every model module so Base.metadata is fully populated for Alembic
autogenerate and for create_all() in tests."""
from dispatch.db.models.tenancy import Organization
from dispatch.db.models.assets import Driver, Tractor, Trailer, PowerUnit, Facility
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, Stop, LoadRequirement
from dispatch.db.models.assignments import Assignment, AssignmentStop
from dispatch.db.models.audit import DispatchRun, DispatchDecision, DispatcherOverride
from dispatch.db.models.reference import FacilityDwellStats, MarketValue
from dispatch.db.models.telemetry import Position

__all__ = [
    "Organization",
    "Driver",
    "Tractor",
    "Trailer",
    "PowerUnit",
    "Facility",
    "HosClock",
    "Load",
    "Stop",
    "LoadRequirement",
    "Assignment",
    "AssignmentStop",
    "DispatchRun",
    "DispatchDecision",
    "DispatcherOverride",
    "FacilityDwellStats",
    "MarketValue",
    "Position",
]
```

- [ ] **Step 3: Thread `organization_id` through `db/models/assets.py`**

Replace the full contents of `src/dispatch/db/models/assets.py` with:

```python
"""Drivers, tractors, trailers, and power units are deliberately separate tables
(architecture §3): equipment type lives on the trailer, endorsements on the
driver, and a power unit is the tuple that actually supplies capacity.

`Facility` is not in the architecture doc's §8 schema, but `stops.facility_id`
and `facility_dwell_stats.facility_id` both reference it, so it must exist for
referential integrity. Recorded in DECISIONS.md as an addition.

Every table here is tenant-owned (multi-tenancy design,
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md): `organization_id`
is required, and what used to be globally-unique identifiers (`cdl_number`,
`unit_number`) are now unique per tenant instead.
"""
from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint, Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import (
    AssetStatus,
    DriverPayType,
    DriverStatus,
    EquipmentType,
)


class Driver(Base):
    __tablename__ = "drivers"
    __table_args__ = (UniqueConstraint("organization_id", "cdl_number", name="uq_drivers_org_cdl_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    cdl_number: Mapped[str]
    domicile_lat: Mapped[float]
    domicile_lon: Mapped[float]
    pay_type: Mapped[DriverPayType] = mapped_column(SAEnum(DriverPayType, native_enum=False))
    pay_rate_cents: Mapped[int]  # cents per mile, cents per hour, or basis points of revenue
    endorsements: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    home_time_promised_by: Mapped[datetime | None]
    target_weekly_miles: Mapped[int] = mapped_column(default=0)
    status: Mapped[DriverStatus] = mapped_column(SAEnum(DriverStatus, native_enum=False), default=DriverStatus.ACTIVE)


class Tractor(Base):
    __tablename__ = "tractors"
    __table_args__ = (UniqueConstraint("organization_id", "unit_number", name="uq_tractors_org_unit_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    unit_number: Mapped[str]
    eld_device_id: Mapped[str | None]
    vin: Mapped[str | None]
    cost_per_mile_cents: Mapped[int]
    status: Mapped[AssetStatus] = mapped_column(SAEnum(AssetStatus, native_enum=False), default=AssetStatus.ACTIVE)


class Trailer(Base):
    __tablename__ = "trailers"
    __table_args__ = (UniqueConstraint("organization_id", "unit_number", name="uq_trailers_org_unit_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    unit_number: Mapped[str]
    equipment_type: Mapped[EquipmentType] = mapped_column(SAEnum(EquipmentType, native_enum=False))
    length_ft: Mapped[int]
    max_weight_lb: Mapped[int]
    has_liftgate: Mapped[bool] = mapped_column(default=False)
    temp_min_f: Mapped[int | None]
    temp_max_f: Mapped[int | None]
    current_lat: Mapped[float | None]
    current_lon: Mapped[float | None]
    current_tractor_id: Mapped[int | None] = mapped_column(ForeignKey("tractors.id"))
    status: Mapped[AssetStatus] = mapped_column(SAEnum(AssetStatus, native_enum=False), default=AssetStatus.ACTIVE)


class PowerUnit(Base):
    """The actual unit of supply: a tractor + driver(s) (+ trailer). `driver_ids`
    is an array, not a scalar, specifically so team operations (two independent
    HOS clocks on one tractor) are expressible — see architecture §3."""

    __tablename__ = "power_units"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    tractor_id: Mapped[int] = mapped_column(ForeignKey("tractors.id"))
    trailer_id: Mapped[int | None] = mapped_column(ForeignKey("trailers.id"))
    driver_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    effective_from: Mapped[datetime]
    effective_to: Mapped[datetime | None]


class Facility(Base):
    """Shipper/receiver/yard identity — not in the architecture doc's schema
    verbatim, but required for stops.facility_id and facility_dwell_stats
    referential integrity. See DECISIONS.md."""

    __tablename__ = "facilities"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    name: Mapped[str]
    lat: Mapped[float]
    lon: Mapped[float]
```

- [ ] **Step 4: Thread `organization_id` through `db/models/hos.py`**

Replace the full contents of `src/dispatch/db/models/hos.py` with:

```python
"""HOS clock cache. Architecture §4.3: the ELD is the source of truth for duty
status, not this table — this is a cache and must be treated as one. `as_of`
is what lets the pipeline degrade to advisory mode when sync lags (Milestone 5+;
the MVP's EldProvider is a stub, see dispatch/hos/eld.py).

`organization_id` is denormalized here (also derivable via driver_id ->
drivers.organization_id) because solver/supply.py queries this table directly
and heavily — see the multi-tenancy design spec's Data model changes section.
"""
from datetime import datetime

from sqlalchemy import Enum as SAEnum, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import DutyStatus, SleeperSplitState


class HosClock(Base):
    __tablename__ = "hos_clocks"

    driver_id: Mapped[int] = mapped_column(ForeignKey("drivers.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    drive_seconds_remaining: Mapped[int]
    window_seconds_remaining: Mapped[int]
    seconds_until_break_required: Mapped[int]
    cycle_seconds_remaining: Mapped[int]
    sleeper_split_state: Mapped[SleeperSplitState] = mapped_column(
        SAEnum(SleeperSplitState, native_enum=False), default=SleeperSplitState.NONE
    )
    current_duty_status: Mapped[DutyStatus] = mapped_column(SAEnum(DutyStatus, native_enum=False))
    as_of: Mapped[datetime]
```

- [ ] **Step 5: Thread `organization_id` through `db/models/loads.py`**

Replace the full contents of `src/dispatch/db/models/loads.py` with:

```python
"""Loads are stop sequences, not origin/destination pairs (architecture §3).
A two-stop load is just the common case, not a special-cased shape."""
from datetime import datetime

from sqlalchemy import ForeignKey, String, UniqueConstraint, Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import AppointmentType, EquipmentType, LoadStatus, StopType


class Load(Base):
    __tablename__ = "loads"
    __table_args__ = (UniqueConstraint("organization_id", "reference_number", name="uq_loads_org_reference_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int | None]
    reference_number: Mapped[str]
    status: Mapped[LoadStatus] = mapped_column(SAEnum(LoadStatus, native_enum=False), default=LoadStatus.NEW)
    revenue_cents: Mapped[int]
    # Price of NOT covering the load — the Ø-row cost in the solver's matrix (§6.1).
    # Without this the "leave uncovered" option cannot be priced at all.
    purchased_transport_cost_cents: Mapped[int | None]
    created_at: Mapped[datetime]


class Stop(Base):
    __tablename__ = "stops"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    sequence: Mapped[int]
    stop_type: Mapped[StopType] = mapped_column(SAEnum(StopType, native_enum=False))
    facility_id: Mapped[int | None] = mapped_column(ForeignKey("facilities.id"))
    lat: Mapped[float]
    lon: Mapped[float]
    appointment_type: Mapped[AppointmentType] = mapped_column(SAEnum(AppointmentType, native_enum=False))
    window_start: Mapped[datetime]
    window_end: Mapped[datetime]
    service_time_minutes: Mapped[int]
    weight_lb: Mapped[int]
    driver_load: Mapped[bool] = mapped_column(default=False)


class LoadRequirement(Base):
    """One row per load: the equipment/endorsement envelope the whole trip must
    satisfy. Kept 1:1 with loads (a load needs one trailer for its whole life),
    not 1:many with stops."""

    __tablename__ = "load_requirements"

    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    equipment_type: Mapped[EquipmentType] = mapped_column(SAEnum(EquipmentType, native_enum=False))
    min_length_ft: Mapped[int]
    max_weight_lb: Mapped[int]
    required_endorsements: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    temp_f: Mapped[int | None]
    team_required: Mapped[bool] = mapped_column(default=False)
```

- [ ] **Step 6: Thread `organization_id` through `db/models/assignments.py`**

Replace the full contents of `src/dispatch/db/models/assignments.py` with:

```python
"""Plan stability (§6.3) and holds (§7) are out of scope for the MVP — nothing
is committed in shadow mode, so nothing can churn. The `state` enum and the
distinction from `dispatch_decisions` (every considered pair) vs. `assignments`
(a committed plan) are kept so V1/V2 can add commitment without a schema change.
TODO(v1): plan-stability switching penalty, see architecture §6.3.
TODO(v1): TTL holds + reaper + idempotency keys, see architecture §7.
"""
from datetime import datetime

from sqlalchemy import ForeignKey, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import AssignmentState


class Assignment(Base):
    __tablename__ = "assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    power_unit_id: Mapped[int] = mapped_column(ForeignKey("power_units.id"))
    state: Mapped[AssignmentState] = mapped_column(
        SAEnum(AssignmentState, native_enum=False), default=AssignmentState.TENTATIVE
    )
    planned_cost_cents: Mapped[int]
    actual_cost_cents: Mapped[int | None]
    created_by: Mapped[str]  # "SOLVER" or "DISPATCHER:{id}"
    created_at: Mapped[datetime]
    committed_at: Mapped[datetime | None]


class AssignmentStop(Base):
    __tablename__ = "assignment_stops"

    assignment_id: Mapped[int] = mapped_column(ForeignKey("assignments.id"), primary_key=True)
    stop_id: Mapped[int] = mapped_column(ForeignKey("stops.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    planned_arrival: Mapped[datetime]
    planned_departure: Mapped[datetime]
    actual_arrival: Mapped[datetime | None]
    actual_departure: Mapped[datetime | None]
```

- [ ] **Step 7: Thread `organization_id` through `db/models/audit.py`**

Replace the full contents of `src/dispatch/db/models/audit.py` with:

```python
"""dispatch_decisions is the product's memory: one row per (truck, load) pair
the solver considered, feasible or not, chosen or not, with the full cost
breakdown (invariant 4). This is not debug logging — it is the entire dataset
shadow mode and the disagreement report (Milestone 5) are built from."""
from datetime import datetime

from sqlalchemy import ForeignKey, Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason


class DispatchRun(Base):
    __tablename__ = "dispatch_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    ran_at: Mapped[datetime]
    horizon_end: Mapped[datetime]
    n_units: Mapped[int]
    n_loads: Mapped[int]
    solver_ms: Mapped[int]
    total_cost_cents: Mapped[int]
    mode: Mapped[DispatchRunMode] = mapped_column(SAEnum(DispatchRunMode, native_enum=False))


class DispatchDecision(Base):
    __tablename__ = "dispatch_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("dispatch_runs.id"))
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    power_unit_id: Mapped[int] = mapped_column(ForeignKey("power_units.id"))
    feasible: Mapped[bool]
    infeasibility_reason: Mapped[InfeasibilityReason | None] = mapped_column(
        SAEnum(InfeasibilityReason, native_enum=False)
    )
    cost_cents: Mapped[int | None]
    cost_breakdown: Mapped[dict | None] = mapped_column(JSONB)
    chosen: Mapped[bool] = mapped_column(default=False)
    # Raw miles, not cents — kept separate from cost_breakdown (whose values
    # must sum exactly to cost_cents, invariant 5) so Milestone 5's empty-mile
    # metric doesn't need to reverse-engineer miles from a dollar figure.
    deadhead_miles: Mapped[float | None]
    loaded_miles: Mapped[float | None]


class DispatcherOverride(Base):
    __tablename__ = "dispatcher_overrides"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("dispatch_runs.id"))
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    solver_unit_id: Mapped[int | None] = mapped_column(ForeignKey("power_units.id"))
    human_unit_id: Mapped[int | None] = mapped_column(ForeignKey("power_units.id"))
    reason_code: Mapped[str | None]
    notes: Mapped[str | None]
    created_at: Mapped[datetime]
```

- [ ] **Step 8: Thread `organization_id` through `db/models/reference.py` (except `MarketValue`)**

Replace the full contents of `src/dispatch/db/models/reference.py` with:

```python
"""Static/slow-moving reference data feeding the Milestone 3 cost model.
facility_dwell_stats starts empty and fills from real ELD arrival/departure
data; market_values starts as a hand-set index per architecture §5.

market_values stays global (no organization_id) — KMA-based market pricing is
industry data, not carrier-specific (multi-tenancy design spec).
"""
from datetime import date

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class FacilityDwellStats(Base):
    __tablename__ = "facility_dwell_stats"

    facility_id: Mapped[int] = mapped_column(ForeignKey("facilities.id"), primary_key=True)
    day_of_week: Mapped[int] = mapped_column(primary_key=True)  # 0=Monday .. 6=Sunday
    hour_bucket: Mapped[int] = mapped_column(primary_key=True)  # 0..23
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    p50_minutes: Mapped[int]
    p90_minutes: Mapped[int]
    sample_size: Mapped[int]


class MarketValue(Base):
    __tablename__ = "market_values"

    kma_code: Mapped[str] = mapped_column(primary_key=True)
    as_of_date: Mapped[date] = mapped_column(primary_key=True)
    value_index: Mapped[int]  # basis points; learned value function is a later seam, not built here
    source: Mapped[str]
```

- [ ] **Step 9: Thread `organization_id` through `db/models/telemetry.py`**

Replace the full contents of `src/dispatch/db/models/telemetry.py` with:

```python
"""GPS history, out of the transactional path (architecture §8). Partitioning by
recorded_at range is a real production concern but not required at MVP scale —
deferred per the anti-goal against over-engineering infrastructure ahead of the
decision logic. TODO(scale): convert to a partitioned table when position volume
warrants it."""
from datetime import datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class Position(Base):
    __tablename__ = "positions"

    tractor_id: Mapped[int] = mapped_column(ForeignKey("tractors.id"), primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    lat: Mapped[float]
    lon: Mapped[float]
    speed_mph: Mapped[float]
    heading: Mapped[float]
    odometer: Mapped[int]
```

- [ ] **Step 10: Edit migration `0001` in place**

Replace the full contents of `alembic/versions/0001_initial_schema.py` with:

```python
"""initial schema — Milestone 0 domain model (architecture §8), extended in
place for the multi-tenancy pivot (see
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md): every
tenant-owned table below carries a required organization_id FK to the new
organizations table, and what used to be globally-unique columns
(cdl_number, unit_number x2, reference_number) are now unique per tenant
instead. market_values is the only table that stays global (industry-wide
reference data, not carrier-specific).

Hand-written rather than autogenerated: the initial schema should be reviewable
in one pass, and autogenerate needs a live DB to diff against, which this
project does not require just to define its starting point.

Edited in place rather than stacking a new migration, consistent with every
prior schema change in this project (see docs/DECISIONS.md) — the project is
still pre-release, so there is no real data to preserve across the edit. The
established workflow after any such edit is `alembic downgrade base &&
alembic upgrade head` followed by reseeding (see HANDOVER.md / README.md),
which is why this migration declares organization_id NOT NULL directly on
every create_table call rather than adding it nullable and backfilling in
three steps — there is never live data present when this migration actually
runs.

Revision ID: 0001
Revises:
Create Date: 2026-08-22
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "facilities",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
    )

    op.create_table(
        "drivers",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("cdl_number", sa.String, nullable=False),
        sa.Column("domicile_lat", sa.Float, nullable=False),
        sa.Column("domicile_lon", sa.Float, nullable=False),
        sa.Column("pay_type", sa.String, nullable=False),
        sa.Column("pay_rate_cents", sa.Integer, nullable=False),
        sa.Column("endorsements", postgresql.ARRAY(sa.String), nullable=False, server_default="{}"),
        sa.Column("home_time_promised_by", sa.DateTime(timezone=True), nullable=True),
        sa.Column("target_weekly_miles", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status", sa.String, nullable=False, server_default="ACTIVE"),
        sa.CheckConstraint("pay_type IN ('PER_MILE','HOURLY','PERCENTAGE')", name="ck_drivers_pay_type"),
        sa.CheckConstraint("status IN ('ACTIVE','ON_LEAVE','TERMINATED')", name="ck_drivers_status"),
        sa.UniqueConstraint("organization_id", "cdl_number", name="uq_drivers_org_cdl_number"),
    )

    op.create_table(
        "tractors",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("unit_number", sa.String, nullable=False),
        sa.Column("eld_device_id", sa.String, nullable=True),
        sa.Column("vin", sa.String, nullable=True),
        sa.Column("cost_per_mile_cents", sa.Integer, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="ACTIVE"),
        sa.CheckConstraint("status IN ('ACTIVE','OUT_OF_SERVICE','RETIRED')", name="ck_tractors_status"),
        sa.UniqueConstraint("organization_id", "unit_number", name="uq_tractors_org_unit_number"),
    )

    op.create_table(
        "trailers",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("unit_number", sa.String, nullable=False),
        sa.Column("equipment_type", sa.String, nullable=False),
        sa.Column("length_ft", sa.Integer, nullable=False),
        sa.Column("max_weight_lb", sa.Integer, nullable=False),
        sa.Column("has_liftgate", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("temp_min_f", sa.Integer, nullable=True),
        sa.Column("temp_max_f", sa.Integer, nullable=True),
        sa.Column("current_lat", sa.Float, nullable=True),
        sa.Column("current_lon", sa.Float, nullable=True),
        sa.Column("current_tractor_id", sa.Integer, sa.ForeignKey("tractors.id"), nullable=True),
        sa.Column("status", sa.String, nullable=False, server_default="ACTIVE"),
        sa.CheckConstraint("equipment_type IN ('DRY_VAN','REEFER','FLATBED','TANKER')", name="ck_trailers_equipment_type"),
        sa.CheckConstraint("status IN ('ACTIVE','OUT_OF_SERVICE','RETIRED')", name="ck_trailers_status"),
        sa.UniqueConstraint("organization_id", "unit_number", name="uq_trailers_org_unit_number"),
    )

    op.create_table(
        "power_units",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("tractor_id", sa.Integer, sa.ForeignKey("tractors.id"), nullable=False),
        sa.Column("trailer_id", sa.Integer, sa.ForeignKey("trailers.id"), nullable=True),
        sa.Column("driver_ids", postgresql.ARRAY(sa.BigInteger), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "hos_clocks",
        sa.Column("driver_id", sa.Integer, sa.ForeignKey("drivers.id"), primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("drive_seconds_remaining", sa.Integer, nullable=False),
        sa.Column("window_seconds_remaining", sa.Integer, nullable=False),
        sa.Column("seconds_until_break_required", sa.Integer, nullable=False),
        sa.Column("cycle_seconds_remaining", sa.Integer, nullable=False),
        sa.Column("sleeper_split_state", sa.String, nullable=False, server_default="NONE"),
        sa.Column("current_duty_status", sa.String, nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sleeper_split_state IN ('NONE','FIRST_PERIOD_BANKED')", name="ck_hos_sleeper_split_state"),
        sa.CheckConstraint("current_duty_status IN ('OFF','SB','D','ON')", name="ck_hos_duty_status"),
    )

    op.create_table(
        "loads",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("customer_id", sa.Integer, nullable=True),
        sa.Column("reference_number", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="NEW"),
        sa.Column("revenue_cents", sa.Integer, nullable=False),
        sa.Column("purchased_transport_cost_cents", sa.Integer, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('NEW','COVERED','IN_TRANSIT','DELIVERED','CANCELLED')", name="ck_loads_status"
        ),
        sa.UniqueConstraint("organization_id", "reference_number", name="uq_loads_org_reference_number"),
    )

    op.create_table(
        "stops",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("load_id", sa.Integer, sa.ForeignKey("loads.id"), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("stop_type", sa.String, nullable=False),
        sa.Column("facility_id", sa.Integer, sa.ForeignKey("facilities.id"), nullable=True),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("appointment_type", sa.String, nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("service_time_minutes", sa.Integer, nullable=False),
        sa.Column("weight_lb", sa.Integer, nullable=False),
        sa.Column("driver_load", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.CheckConstraint("stop_type IN ('PICKUP','DELIVERY','TRAILER_SWAP')", name="ck_stops_stop_type"),
        sa.CheckConstraint("appointment_type IN ('STRICT','WINDOW','FCFS')", name="ck_stops_appointment_type"),
        sa.UniqueConstraint("load_id", "sequence", name="uq_stops_load_sequence"),
    )

    op.create_table(
        "load_requirements",
        sa.Column("load_id", sa.Integer, sa.ForeignKey("loads.id"), primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("equipment_type", sa.String, nullable=False),
        sa.Column("min_length_ft", sa.Integer, nullable=False),
        sa.Column("max_weight_lb", sa.Integer, nullable=False),
        sa.Column("required_endorsements", postgresql.ARRAY(sa.String), nullable=False, server_default="{}"),
        sa.Column("temp_f", sa.Integer, nullable=True),
        sa.Column("team_required", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "equipment_type IN ('DRY_VAN','REEFER','FLATBED','TANKER')", name="ck_load_requirements_equipment_type"
        ),
    )

    op.create_table(
        "assignments",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("load_id", sa.Integer, sa.ForeignKey("loads.id"), nullable=False),
        sa.Column("power_unit_id", sa.Integer, sa.ForeignKey("power_units.id"), nullable=False),
        sa.Column("state", sa.String, nullable=False, server_default="TENTATIVE"),
        sa.Column("planned_cost_cents", sa.Integer, nullable=False),
        sa.Column("actual_cost_cents", sa.Integer, nullable=True),
        sa.Column("created_by", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('TENTATIVE','OFFERED','COMMITTED','EN_ROUTE','COMPLETED','CANCELLED')",
            name="ck_assignments_state",
        ),
    )

    op.create_table(
        "assignment_stops",
        sa.Column("assignment_id", sa.Integer, sa.ForeignKey("assignments.id"), primary_key=True),
        sa.Column("stop_id", sa.Integer, sa.ForeignKey("stops.id"), primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("planned_arrival", sa.DateTime(timezone=True), nullable=False),
        sa.Column("planned_departure", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actual_arrival", sa.DateTime(timezone=True), nullable=True),
        sa.Column("actual_departure", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "dispatch_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("ran_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("horizon_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("n_units", sa.Integer, nullable=False),
        sa.Column("n_loads", sa.Integer, nullable=False),
        sa.Column("solver_ms", sa.Integer, nullable=False),
        sa.Column("total_cost_cents", sa.Integer, nullable=False),
        sa.Column("mode", sa.String, nullable=False),
        sa.CheckConstraint("mode IN ('SHADOW','ADVISORY','AUTO')", name="ck_dispatch_runs_mode"),
    )

    op.create_table(
        "dispatch_decisions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("run_id", sa.Integer, sa.ForeignKey("dispatch_runs.id"), nullable=False),
        sa.Column("load_id", sa.Integer, sa.ForeignKey("loads.id"), nullable=False),
        sa.Column("power_unit_id", sa.Integer, sa.ForeignKey("power_units.id"), nullable=False),
        sa.Column("feasible", sa.Boolean, nullable=False),
        sa.Column("infeasibility_reason", sa.String, nullable=True),
        sa.Column("cost_cents", sa.Integer, nullable=True),
        sa.Column("cost_breakdown", postgresql.JSONB, nullable=True),
        sa.Column("chosen", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("deadhead_miles", sa.Float, nullable=True),
        sa.Column("loaded_miles", sa.Float, nullable=True),
        sa.CheckConstraint(
            "infeasibility_reason IS NULL OR infeasibility_reason IN "
            "('HOS_DRIVE','HOS_WINDOW','HOS_CYCLE','MISSED_APPOINTMENT','ENDORSEMENT',"
            "'EQUIPMENT_MISMATCH','WEIGHT_LENGTH','TEAM_REQUIRED','OUTSIDE_HORIZON','NO_ROUTE')",
            name="ck_dispatch_decisions_infeasibility_reason",
        ),
    )
    op.create_index(
        "ix_dispatch_decisions_run_id", "dispatch_decisions", ["run_id"]
    )

    op.create_table(
        "dispatcher_overrides",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("run_id", sa.Integer, sa.ForeignKey("dispatch_runs.id"), nullable=False),
        sa.Column("load_id", sa.Integer, sa.ForeignKey("loads.id"), nullable=False),
        sa.Column("solver_unit_id", sa.Integer, sa.ForeignKey("power_units.id"), nullable=True),
        sa.Column("human_unit_id", sa.Integer, sa.ForeignKey("power_units.id"), nullable=True),
        sa.Column("reason_code", sa.String, nullable=True),
        sa.Column("notes", sa.String, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "facility_dwell_stats",
        sa.Column("facility_id", sa.Integer, sa.ForeignKey("facilities.id"), primary_key=True),
        sa.Column("day_of_week", sa.Integer, primary_key=True),
        sa.Column("hour_bucket", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("p50_minutes", sa.Integer, nullable=False),
        sa.Column("p90_minutes", sa.Integer, nullable=False),
        sa.Column("sample_size", sa.Integer, nullable=False),
    )

    op.create_table(
        "market_values",
        sa.Column("kma_code", sa.String, primary_key=True),
        sa.Column("as_of_date", sa.Date, primary_key=True),
        sa.Column("value_index", sa.Integer, nullable=False),
        sa.Column("source", sa.String, nullable=False),
    )

    # Not partitioned yet — see dispatch/db/models/telemetry.py TODO.
    op.create_table(
        "positions",
        sa.Column("tractor_id", sa.Integer, sa.ForeignKey("tractors.id"), primary_key=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("speed_mph", sa.Float, nullable=False),
        sa.Column("heading", sa.Float, nullable=False),
        sa.Column("odometer", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("positions")
    op.drop_table("market_values")
    op.drop_table("facility_dwell_stats")
    op.drop_table("dispatcher_overrides")
    op.drop_index("ix_dispatch_decisions_run_id", table_name="dispatch_decisions")
    op.drop_table("dispatch_decisions")
    op.drop_table("dispatch_runs")
    op.drop_table("assignment_stops")
    op.drop_table("assignments")
    op.drop_table("load_requirements")
    op.drop_table("stops")
    op.drop_table("loads")
    op.drop_table("hos_clocks")
    op.drop_table("power_units")
    op.drop_table("trailers")
    op.drop_table("tractors")
    op.drop_table("drivers")
    op.drop_table("facilities")
    op.drop_table("organizations")
```

- [ ] **Step 11: Add `make_organization`/`org_id` test fixtures to `conftest.py`**

Replace the full contents of `tests/conftest.py` with:

```python
"""Test DB fixture. Uses an in-memory SQLite engine, not Postgres — this is a
model round-trip / ORM-shape check (Milestone 0's gate), not a migration test.
Real migrations are exercised against Postgres via `alembic upgrade head`
(see README). SQLite can't express ARRAY/JSONB natively; the model layer is
written against those types intentionally (they are real Postgres features
the schema depends on), so this fixture swaps in JSON-backed equivalents only
for the columns SQLite cannot represent, purely so the round-trip test can run
without a live Postgres instance.
"""
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.types import DateTime, JSON, TypeDecorator

from dispatch.db.base import Base
from dispatch.db import models  # noqa: F401 — populates Base.metadata
from dispatch.db.models.tenancy import Organization


class _UTCDateTime(TypeDecorator):
    """SQLite has no real timestamptz type — it silently hands back naive
    datetimes even for columns declared DateTime(timezone=True), unlike
    Postgres. This makes the round trip UTC-aware so solver code that
    compares DB-sourced datetimes against tz-aware `now`/`horizon_end`
    values behaves the same under this fixture as it does against real
    Postgres — a test-fixture concern only, not a production code path."""

    impl = DateTime
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


@pytest.fixture()
def sqlite_session():
    # Swap Postgres-only ARRAY/JSONB for SQLite-compatible JSON so create_all works.
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                column.type = JSON()
            elif isinstance(column.type, DateTime) and column.type.timezone:
                column.type = _UTCDateTime()

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def make_organization(sqlite_session):
    """Factory fixture for tests that need one or more tenants: call with a
    name to create a new organization, get back its id. Use directly for
    cross-tenant-leak tests that need two or more organizations; use `org_id`
    below for tests that only need a single tenant to exist."""

    def _make(name: str) -> int:
        org = Organization(name=name, created_at=datetime.now(timezone.utc))
        sqlite_session.add(org)
        sqlite_session.commit()
        return org.id

    return _make


@pytest.fixture()
def org_id(make_organization):
    return make_organization("Test Org")
```

- [ ] **Step 12: Update `tests/test_models_roundtrip.py` for the new required column, and add the composite-uniqueness test**

Replace the full contents of `tests/test_models_roundtrip.py` with:

```python
"""Milestone 0 gate: every table in the domain model can be written and read
back with the right shape. Not a business-logic test — HOS, cost, and solver
correctness are Milestones 1, 3, and 4."""
from datetime import date, datetime, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.assignments import Assignment, AssignmentStop
from dispatch.db.models.audit import DispatchDecision, DispatchRun, DispatcherOverride
from dispatch.db.models.enums import (
    AppointmentType,
    AssignmentState,
    DispatchRunMode,
    DriverPayType,
    DutyStatus,
    EquipmentType,
    LoadStatus,
    SleeperSplitState,
    StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.reference import FacilityDwellStats, MarketValue
from dispatch.db.models.telemetry import Position


def test_asset_split_round_trip(sqlite_session, org_id):
    """Driver, tractor, trailer are separate rows; a power unit ties them
    together with an array of driver ids so team ops are expressible."""
    driver1 = Driver(
        organization_id=org_id, cdl_number="CDL-1", domicile_lat=44.98, domicile_lon=-93.27,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=["HAZMAT"],
    )
    driver2 = Driver(
        organization_id=org_id, cdl_number="CDL-2", domicile_lat=44.98, domicile_lon=-93.27,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=58, endorsements=[],
    )
    tractor = Tractor(organization_id=org_id, unit_number="T-1", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=org_id, unit_number="R-1", equipment_type=EquipmentType.REEFER, length_ft=53, max_weight_lb=44000)
    sqlite_session.add_all([driver1, driver2, tractor, trailer])
    sqlite_session.flush()

    team_unit = PowerUnit(
        organization_id=org_id,
        tractor_id=tractor.id,
        trailer_id=trailer.id,
        driver_ids=[driver1.id, driver2.id],
        effective_from=datetime.now(timezone.utc),
    )
    sqlite_session.add(team_unit)
    sqlite_session.commit()

    fetched = sqlite_session.get(PowerUnit, team_unit.id)
    assert fetched.driver_ids == [driver1.id, driver2.id]
    assert sqlite_session.get(Driver, driver1.id).endorsements == ["HAZMAT"]
    assert sqlite_session.get(Trailer, trailer.id).equipment_type == EquipmentType.REEFER


def test_same_cdl_number_is_allowed_across_different_organizations(sqlite_session, make_organization):
    """Proves the multi-tenancy design's composite UNIQUE(organization_id,
    cdl_number) actually replaced the old globally-unique constraint — two
    tenants each seeding a driver named CDL-100000 (as dispatch.seed.generate
    would with the same rng_seed) must not collide."""
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    driver_a = Driver(organization_id=org_a, cdl_number="CDL-100000", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    driver_b = Driver(organization_id=org_b, cdl_number="CDL-100000", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    sqlite_session.add_all([driver_a, driver_b])
    sqlite_session.commit()  # must not raise IntegrityError

    assert sqlite_session.get(Driver, driver_a.id).cdl_number == "CDL-100000"
    assert sqlite_session.get(Driver, driver_b.id).cdl_number == "CDL-100000"


def test_load_is_a_stop_sequence_not_a_pair(sqlite_session, org_id):
    """A load with 2 pickups + 1 delivery must round-trip as three ordered
    stops, not collapse to origin/destination."""
    facility_a = Facility(organization_id=org_id, name="A", lat=41.0, lon=-91.0)
    facility_b = Facility(organization_id=org_id, name="B", lat=42.0, lon=-90.0)
    facility_c = Facility(organization_id=org_id, name="C", lat=43.0, lon=-89.0)
    sqlite_session.add_all([facility_a, facility_b, facility_c])
    sqlite_session.flush()

    load = Load(
        organization_id=org_id,
        reference_number="L-TEST-0001",
        status=LoadStatus.NEW,
        revenue_cents=150000,
        purchased_transport_cost_cents=172500,
        created_at=datetime.now(timezone.utc),
    )
    sqlite_session.add(load)
    sqlite_session.flush()

    sqlite_session.add(
        LoadRequirement(
            organization_id=org_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN,
            min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False,
        )
    )
    now = datetime.now(timezone.utc)
    for seq, (stop_type, facility) in enumerate(
        [(StopType.PICKUP, facility_a), (StopType.PICKUP, facility_b), (StopType.DELIVERY, facility_c)], start=1
    ):
        sqlite_session.add(
            Stop(
                organization_id=org_id, load_id=load.id, sequence=seq, stop_type=stop_type, facility_id=facility.id,
                lat=facility.lat, lon=facility.lon, appointment_type=AppointmentType.WINDOW,
                window_start=now, window_end=now, service_time_minutes=45, weight_lb=20000, driver_load=False,
            )
        )
    sqlite_session.commit()

    stops = sqlite_session.query(Stop).filter_by(load_id=load.id).order_by(Stop.sequence).all()
    assert [s.stop_type for s in stops] == [StopType.PICKUP, StopType.PICKUP, StopType.DELIVERY]
    req = sqlite_session.get(LoadRequirement, load.id)
    assert req.equipment_type == EquipmentType.DRY_VAN


def test_hos_clock_round_trip(sqlite_session, org_id):
    driver = Driver(
        organization_id=org_id, cdl_number="CDL-3", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.HOURLY, pay_rate_cents=2500, endorsements=[],
    )
    sqlite_session.add(driver)
    sqlite_session.flush()

    sqlite_session.add(
        HosClock(
            organization_id=org_id,
            driver_id=driver.id,
            drive_seconds_remaining=39600,
            window_seconds_remaining=50400,
            seconds_until_break_required=28800,
            cycle_seconds_remaining=252000,
            sleeper_split_state=SleeperSplitState.NONE,
            current_duty_status=DutyStatus.OFF,
            as_of=datetime.now(timezone.utc),
        )
    )
    sqlite_session.commit()

    clock = sqlite_session.get(HosClock, driver.id)
    assert clock.drive_seconds_remaining == 39600
    assert clock.current_duty_status == DutyStatus.OFF


def test_dispatch_decision_logs_infeasible_and_feasible_pairs(sqlite_session, org_id):
    """Invariant 4: every considered pair is logged, feasible or not, with a
    cost breakdown — this is the shadow-mode dataset, not debug logging."""
    tractor = Tractor(organization_id=org_id, unit_number="T-9", cost_per_mile_cents=60)
    trailer = Trailer(organization_id=org_id, unit_number="R-9", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000)
    driver = Driver(
        organization_id=org_id, cdl_number="CDL-9", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
    )
    sqlite_session.add_all([tractor, trailer, driver])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=org_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=datetime.now(timezone.utc))
    load = Load(organization_id=org_id, reference_number="L-TEST-0002", status=LoadStatus.NEW, revenue_cents=100000, purchased_transport_cost_cents=115000, created_at=datetime.now(timezone.utc))
    sqlite_session.add_all([unit, load])
    sqlite_session.flush()

    run = DispatchRun(
        organization_id=org_id, ran_at=datetime.now(timezone.utc), horizon_end=datetime.now(timezone.utc),
        n_units=1, n_loads=1, solver_ms=5, total_cost_cents=41200, mode=DispatchRunMode.SHADOW,
    )
    sqlite_session.add(run)
    sqlite_session.flush()

    breakdown = {"deadhead_cost_cents": 4800, "driver_pay_cents": 36400}
    assert sum(breakdown.values()) == 41200  # invariant 5: breakdown sums exactly to total

    sqlite_session.add(
        DispatchDecision(
            organization_id=org_id, run_id=run.id, load_id=load.id, power_unit_id=unit.id,
            feasible=True, infeasibility_reason=None, cost_cents=41200,
            cost_breakdown=breakdown, chosen=True,
        )
    )
    sqlite_session.add(
        DispatcherOverride(
            organization_id=org_id, run_id=run.id, load_id=load.id, solver_unit_id=unit.id, human_unit_id=None,
            reason_code="CUSTOMER_PREFERENCE", notes="test", created_at=datetime.now(timezone.utc),
        )
    )
    sqlite_session.commit()

    decision = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).one()
    assert decision.chosen is True
    assert decision.cost_breakdown == breakdown


def test_assignment_state_defaults_tentative_and_stays_uncommitted(sqlite_session, org_id):
    """MVP is read-only w.r.t. operations (invariant 7): assignments produced
    in shadow mode default to TENTATIVE and are never auto-committed."""
    tractor = Tractor(organization_id=org_id, unit_number="T-5", cost_per_mile_cents=60)
    driver = Driver(organization_id=org_id, cdl_number="CDL-5", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    sqlite_session.add_all([tractor, driver])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=org_id, tractor_id=tractor.id, driver_ids=[driver.id], effective_from=datetime.now(timezone.utc))
    load = Load(organization_id=org_id, reference_number="L-TEST-0003", status=LoadStatus.NEW, revenue_cents=100000, created_at=datetime.now(timezone.utc))
    sqlite_session.add_all([unit, load])
    sqlite_session.flush()

    assignment = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=unit.id, planned_cost_cents=50000,
        created_by="SOLVER", created_at=datetime.now(timezone.utc),
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()

    fetched = sqlite_session.get(Assignment, assignment.id)
    assert fetched.state == AssignmentState.TENTATIVE
    assert fetched.committed_at is None


def test_reference_and_telemetry_tables_round_trip(sqlite_session, org_id):
    facility = Facility(organization_id=org_id, name="Test Yard", lat=41.5, lon=-90.5)
    sqlite_session.add(facility)
    sqlite_session.flush()

    tractor = Tractor(organization_id=org_id, unit_number="T-7", cost_per_mile_cents=60)
    sqlite_session.add(tractor)
    sqlite_session.flush()

    sqlite_session.add(FacilityDwellStats(organization_id=org_id, facility_id=facility.id, day_of_week=2, hour_bucket=14, p50_minutes=90, p90_minutes=180, sample_size=12))
    sqlite_session.add(MarketValue(kma_code="MSP", as_of_date=date.today(), value_index=105, source="hand_set_seed_v1"))
    sqlite_session.add(Position(organization_id=org_id, tractor_id=tractor.id, recorded_at=datetime.now(timezone.utc), lat=41.5, lon=-90.5, speed_mph=62.0, heading=180.0, odometer=123456))
    sqlite_session.commit()

    assert sqlite_session.query(FacilityDwellStats).count() == 1
    assert sqlite_session.query(MarketValue).count() == 1
    assert sqlite_session.query(Position).count() == 1
```

Note `MarketValue` gets no `organization_id` — it stays global, per the spec.

- [ ] **Step 13: Run the full test suite to verify the schema change**

Run: `.venv/Scripts/pytest.exe -q`
Expected: All tests pass, including the two new tests in `test_models_roundtrip.py`. (Every other test file still constructs the old, now-invalid rows without `organization_id` — those failures are expected here and get fixed task-by-task below; if you want a clean run at this checkpoint, run just `pytest tests/test_models_roundtrip.py -v` instead, which should be fully green.)

- [ ] **Step 14: Commit**

```bash
git add src/dispatch/db/models/ alembic/versions/0001_initial_schema.py tests/conftest.py tests/test_models_roundtrip.py
git commit -m "feat: add organizations table and thread organization_id through every tenant-owned table"
```

---

## Task 2: Thread `organization_id` through the seed generator

**Files:**
- Modify: `src/dispatch/seed/generate.py`
- Create: `tests/seed/__init__.py`
- Create: `tests/seed/test_generate.py`
- Test: `tests/seed/test_generate.py`

**Interfaces:**
- Consumes: `Organization` from `dispatch.db.models.tenancy` (Task 1).
- Produces: `get_or_create_organization(session: Session, name: str) -> Organization` — looked up by `name`, created if missing. `seed_facilities(session, rng, organization_id) -> list[Facility]`, `seed_fleet(session, rng, now, organization_id, n_power_units=...) -> list[PowerUnit]`, `seed_loads_for_day(session, rng, facilities, day, n_loads, start_ref_idx, organization_id) -> None`, and `run(..., organization_name="Demo Carrier") -> int` (returns the resolved `organization_id`) — all consumed by Task 11's script updates.

- [ ] **Step 1: Write the new tests (they fail — `organization_id` isn't a parameter yet)**

Create `tests/seed/__init__.py` (empty file).

Create `tests/seed/test_generate.py`:

```python
"""seed/generate.py's multi-tenancy threading: every seeded row carries the
requested organization_id, and get_or_create_organization is idempotent by
name."""
import random
from datetime import date, datetime, timezone

from dispatch.db.models.assets import Driver, PowerUnit, Tractor, Trailer
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.tenancy import Organization
from dispatch.seed.generate import get_or_create_organization, seed_facilities, seed_fleet, seed_loads_for_day

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_get_or_create_organization_creates_once_and_reuses_by_name(sqlite_session):
    first = get_or_create_organization(sqlite_session, "Acme Trucking")
    sqlite_session.commit()
    second = get_or_create_organization(sqlite_session, "Acme Trucking")
    sqlite_session.commit()

    assert first.id == second.id
    assert sqlite_session.query(Organization).filter_by(name="Acme Trucking").count() == 1


def test_get_or_create_organization_creates_separate_rows_for_different_names(sqlite_session):
    acme = get_or_create_organization(sqlite_session, "Acme Trucking")
    globex = get_or_create_organization(sqlite_session, "Globex Freight")
    sqlite_session.commit()

    assert acme.id != globex.id


def test_seed_fleet_tags_every_row_with_the_given_organization(sqlite_session, org_id):
    rng = random.Random(1)
    seed_fleet(sqlite_session, rng, NOW, org_id, n_power_units=3)
    sqlite_session.commit()

    assert sqlite_session.query(Driver).count() == 4  # 3 + 1 for the team's second seat
    assert all(d.organization_id == org_id for d in sqlite_session.query(Driver).all())
    assert all(t.organization_id == org_id for t in sqlite_session.query(Tractor).all())
    assert all(t.organization_id == org_id for t in sqlite_session.query(Trailer).all())
    assert all(p.organization_id == org_id for p in sqlite_session.query(PowerUnit).all())
    assert all(h.organization_id == org_id for h in sqlite_session.query(HosClock).all())


def test_seed_loads_for_day_tags_every_row_with_the_given_organization(sqlite_session, org_id):
    rng = random.Random(1)
    facilities = seed_facilities(sqlite_session, rng, org_id)
    sqlite_session.commit()

    seed_loads_for_day(sqlite_session, rng, facilities, date(2026, 1, 1), n_loads=5, start_ref_idx=0, organization_id=org_id)
    sqlite_session.commit()

    assert sqlite_session.query(Load).count() == 5
    assert all(l.organization_id == org_id for l in sqlite_session.query(Load).all())
    assert all(r.organization_id == org_id for r in sqlite_session.query(LoadRequirement).all())
    assert all(s.organization_id == org_id for s in sqlite_session.query(Stop).all())


def test_seeding_two_organizations_with_the_same_rng_seed_does_not_collide_on_cdl_number(sqlite_session, make_organization):
    """The whole point of the composite UNIQUE(organization_id, cdl_number)
    constraint: two tenants seeded with the same deterministic rng_seed
    produce the same CDL numbers, and that must be fine now."""
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")

    seed_fleet(sqlite_session, random.Random(42), NOW, org_a, n_power_units=2)
    sqlite_session.commit()
    seed_fleet(sqlite_session, random.Random(42), NOW, org_b, n_power_units=2)
    sqlite_session.commit()  # must not raise IntegrityError

    cdl_numbers_a = {d.cdl_number for d in sqlite_session.query(Driver).filter_by(organization_id=org_a)}
    cdl_numbers_b = {d.cdl_number for d in sqlite_session.query(Driver).filter_by(organization_id=org_b)}
    assert cdl_numbers_a == cdl_numbers_b  # same seed -> same CDL numbers, now allowed across tenants
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `.venv/Scripts/pytest.exe tests/seed/test_generate.py -v`
Expected: FAIL — `ImportError: cannot import name 'get_or_create_organization'` (it doesn't exist yet), and/or `TypeError: seed_fleet() missing 1 required positional argument: 'organization_id'`.

- [ ] **Step 3: Implement `organization_id` threading in `seed/generate.py`**

Replace the full contents of `src/dispatch/seed/generate.py` with:

```python
"""Synthetic fleet + load generator (architecture-doc Milestone 0 requirement):
60 power units across a Midwest footprint, mixed dry van and reefer, a few
hazmat-endorsed drivers, one team, and ~150 loads/day with a realistic mix of
strict appointments, windows, FCFS, and multi-stop loads.

Fully deterministic: every random draw comes from a single seeded
random.Random instance, never the global `random` module, so the same
(rng_seed, days) always produces byte-identical rows (invariant 8's spirit
applied to test data, not just the solver) — now byte-identical per tenant,
too: two organizations seeded with the same rng_seed get the same CDL
numbers/unit numbers, which is fine now that those are unique per tenant
(multi-tenancy design spec) rather than globally.
"""
import argparse
import random
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.base import SessionLocal, engine, Base
from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import (
    AppointmentType,
    DriverPayType,
    DriverStatus,
    DutyStatus,
    EquipmentType,
    LoadStatus,
    SleeperSplitState,
    StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.reference import MarketValue
from dispatch.db.models.tenancy import Organization
from dispatch.seed.midwest import KMA_BY_CITY, MIDWEST_CITIES

N_POWER_UNITS = 60
N_HAZMAT_DRIVERS = 8
LOADS_PER_DAY_DEFAULT = 150
DEFAULT_ORGANIZATION_NAME = "Demo Carrier"

HOS_DRIVE_LIMIT_S = 11 * 3600
HOS_WINDOW_LIMIT_S = 14 * 3600
HOS_BREAK_THRESHOLD_S = 8 * 3600
HOS_CYCLE_LIMIT_S = 70 * 3600


def _jitter(rng: random.Random, value: float, spread: float = 0.05) -> float:
    return value + rng.uniform(-spread, spread)


def get_or_create_organization(session: Session, name: str) -> Organization:
    """Looks up a tenant by name, creating it if it doesn't exist yet. Used by
    both the seed CLI and the demo scripts so repeated runs against the same
    tenant name reuse the same organization_id instead of creating a new
    tenant every time."""
    org = session.scalar(select(Organization).where(Organization.name == name))
    if org is None:
        org = Organization(name=name, created_at=datetime.now(timezone.utc))
        session.add(org)
        session.flush()
    return org


def seed_facilities(session: Session, rng: random.Random, organization_id: int) -> list[Facility]:
    facilities = []
    for city, state, lat, lon in MIDWEST_CITIES:
        f = Facility(organization_id=organization_id, name=f"{city}, {state}", lat=lat, lon=lon)
        session.add(f)
        facilities.append(f)
    session.flush()
    return facilities


def seed_market_values(session: Session, rng: random.Random, as_of: date) -> None:
    seen_kmas = set()
    for city_state, kma in KMA_BY_CITY.items():
        if kma in seen_kmas:
            continue
        seen_kmas.add(kma)
        # Hand-set index, not learned — architecture §5 "v1 of the term."
        # No organization_id: market_values is global reference data, not
        # carrier-specific (multi-tenancy design spec).
        session.add(
            MarketValue(
                kma_code=kma,
                as_of_date=as_of,
                value_index=rng.randint(80, 130),  # 100 = neutral; >100 = tight/hot market
                source="hand_set_seed_v1",
            )
        )


def seed_fleet(
    session: Session, rng: random.Random, now: datetime, organization_id: int, n_power_units: int = N_POWER_UNITS
) -> list[PowerUnit]:
    drivers: list[Driver] = []
    for i in range(n_power_units + 1):  # +1 because the one team needs a second driver
        city, state, lat, lon = rng.choice(MIDWEST_CITIES)
        d = Driver(
            organization_id=organization_id,
            cdl_number=f"CDL-{100000 + i}",
            domicile_lat=lat,
            domicile_lon=lon,
            pay_type=DriverPayType.PER_MILE,
            pay_rate_cents=rng.randint(55, 70),  # cents per mile
            endorsements=[],
            home_time_promised_by=now + timedelta(days=rng.randint(2, 10)),
            target_weekly_miles=rng.randint(2200, 3200),
            status=DriverStatus.ACTIVE,
        )
        drivers.append(d)
        session.add(d)
    session.flush()

    hazmat_drivers = rng.sample(drivers, min(N_HAZMAT_DRIVERS, len(drivers)))
    for d in hazmat_drivers:
        d.endorsements = ["HAZMAT"]

    tractors: list[Tractor] = []
    trailers: list[Trailer] = []
    for i in range(n_power_units):
        tractors.append(
            Tractor(
                organization_id=organization_id,
                unit_number=f"T-{1000 + i}",
                eld_device_id=f"ELD-{1000 + i}",
                vin=f"1FUJA6CV{100000 + i:06d}",
                cost_per_mile_cents=rng.randint(55, 75),
            )
        )
        equipment_type = EquipmentType.DRY_VAN if rng.random() < 0.7 else EquipmentType.REEFER
        temp_min = temp_max = None
        if equipment_type == EquipmentType.REEFER:
            temp_min, temp_max = 34, 38
        trailers.append(
            Trailer(
                organization_id=organization_id,
                unit_number=f"R-{2000 + i}",
                equipment_type=equipment_type,
                length_ft=53,
                max_weight_lb=44000,
                has_liftgate=rng.random() < 0.1,
                temp_min_f=temp_min,
                temp_max_f=temp_max,
            )
        )
    session.add_all(tractors)
    session.add_all(trailers)
    session.flush()

    for tractor, trailer in zip(tractors, trailers):
        trailer.current_tractor_id = tractor.id
        city, state, lat, lon = rng.choice(MIDWEST_CITIES)
        trailer.current_lat = _jitter(rng, lat)
        trailer.current_lon = _jitter(rng, lon)

    power_units: list[PowerUnit] = []
    solo_drivers = drivers[:n_power_units]  # last one held back for the team's second seat
    team_second_driver = drivers[n_power_units]
    for i, (tractor, trailer, driver) in enumerate(zip(tractors, trailers, solo_drivers)):
        driver_ids = [driver.id]
        if i == 0:  # exactly one team power unit, per Milestone 0 spec
            driver_ids.append(team_second_driver.id)
        power_units.append(
            PowerUnit(
                organization_id=organization_id,
                tractor_id=tractor.id,
                trailer_id=trailer.id,
                driver_ids=driver_ids,
                effective_from=now - timedelta(days=30),
                effective_to=None,
            )
        )
    session.add_all(power_units)
    session.flush()

    for d in drivers:
        session.add(
            HosClock(
                organization_id=organization_id,
                driver_id=d.id,
                drive_seconds_remaining=rng.randint(0, HOS_DRIVE_LIMIT_S),
                window_seconds_remaining=rng.randint(0, HOS_WINDOW_LIMIT_S),
                seconds_until_break_required=rng.randint(0, HOS_BREAK_THRESHOLD_S),
                cycle_seconds_remaining=rng.randint(0, HOS_CYCLE_LIMIT_S),
                sleeper_split_state=SleeperSplitState.NONE,
                current_duty_status=rng.choice([DutyStatus.OFF, DutyStatus.D, DutyStatus.ON]),
                as_of=now,
            )
        )

    return power_units


_APPT_WEIGHTS = [(AppointmentType.STRICT, 0.25), (AppointmentType.WINDOW, 0.50), (AppointmentType.FCFS, 0.25)]


def _pick_appointment_type(rng: random.Random) -> AppointmentType:
    r = rng.random()
    cumulative = 0.0
    for appt_type, weight in _APPT_WEIGHTS:
        cumulative += weight
        if r <= cumulative:
            return appt_type
    return _APPT_WEIGHTS[-1][0]


def _stop_shape(rng: random.Random) -> list[str]:
    """Returns a list like ['PICKUP', 'DELIVERY'] describing the stop sequence."""
    r = rng.random()
    if r < 0.70:
        return ["PICKUP", "DELIVERY"]
    if r < 0.85:
        return ["PICKUP", "PICKUP", "DELIVERY"]
    if r < 0.95:
        return ["PICKUP", "DELIVERY", "DELIVERY"]
    return ["PICKUP", "PICKUP", "DELIVERY", "DELIVERY"]


def seed_loads_for_day(
    session: Session, rng: random.Random, facilities: list[Facility], day: date, n_loads: int, start_ref_idx: int,
    organization_id: int,
) -> None:
    day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)

    for i in range(n_loads):
        ref_idx = start_ref_idx + i
        equipment_type = EquipmentType.DRY_VAN if rng.random() < 0.7 else EquipmentType.REEFER
        requires_hazmat = rng.random() < 0.05
        requires_team = rng.random() < 0.02

        revenue_cents = rng.randint(80000, 350000)
        load = Load(
            organization_id=organization_id,
            reference_number=f"L-{day.isoformat()}-{ref_idx:05d}",
            status=LoadStatus.NEW,
            revenue_cents=revenue_cents,
            purchased_transport_cost_cents=round(revenue_cents * 1.15),
            created_at=day_start + timedelta(hours=rng.uniform(0, 20)),
        )
        session.add(load)
        session.flush()

        session.add(
            LoadRequirement(
                organization_id=organization_id,
                load_id=load.id,
                equipment_type=equipment_type,
                min_length_ft=53,
                max_weight_lb=44000,
                required_endorsements=["HAZMAT"] if requires_hazmat else [],
                temp_f=36 if equipment_type == EquipmentType.REEFER else None,
                team_required=requires_team,
            )
        )

        shape = _stop_shape(rng)
        stop_facilities = rng.sample(facilities, k=len(shape)) if len(facilities) >= len(shape) else [
            rng.choice(facilities) for _ in shape
        ]
        cursor = load.created_at + timedelta(hours=rng.uniform(2, 6))
        for seq, (stop_type_str, facility) in enumerate(zip(shape, stop_facilities), start=1):
            stop_type = StopType.PICKUP if stop_type_str == "PICKUP" else StopType.DELIVERY
            appt_type = _pick_appointment_type(rng)

            if appt_type == AppointmentType.STRICT:
                window_start = window_end = cursor
            elif appt_type == AppointmentType.WINDOW:
                window_start = cursor
                window_end = cursor + timedelta(hours=rng.uniform(1, 3))
            else:  # FCFS
                window_start = cursor
                window_end = cursor + timedelta(hours=rng.uniform(6, 9))

            session.add(
                Stop(
                    organization_id=organization_id,
                    load_id=load.id,
                    sequence=seq,
                    stop_type=stop_type,
                    facility_id=facility.id,
                    lat=_jitter(rng, facility.lat),
                    lon=_jitter(rng, facility.lon),
                    appointment_type=appt_type,
                    window_start=window_start,
                    window_end=window_end,
                    service_time_minutes=rng.randint(30, 60) if stop_type == StopType.PICKUP else rng.randint(45, 90),
                    weight_lb=rng.randint(15000, 44000),
                    driver_load=rng.random() < 0.15,
                )
            )
            cursor = window_end + timedelta(hours=rng.uniform(3, 10))


def run(
    days: int = 1,
    loads_per_day: int = LOADS_PER_DAY_DEFAULT,
    rng_seed: int = 42,
    n_power_units: int = N_POWER_UNITS,
    organization_name: str = DEFAULT_ORGANIZATION_NAME,
) -> int:
    rng = random.Random(rng_seed)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    today = now.date()

    Base.metadata.create_all(bind=engine, checkfirst=True)

    with SessionLocal() as session:
        organization = get_or_create_organization(session, organization_name)
        organization_id = organization.id
        session.commit()

        facilities = seed_facilities(session, rng, organization_id)
        seed_market_values(session, rng, today)
        seed_fleet(session, rng, now, organization_id, n_power_units=n_power_units)

        for day_idx in range(days):
            day = today - timedelta(days=(days - 1 - day_idx))
            seed_loads_for_day(
                session, rng, facilities, day, loads_per_day, start_ref_idx=day_idx * loads_per_day,
                organization_id=organization_id,
            )

        session.commit()

    print(
        f"Seeded organization {organization_id} ({organization_name!r}): {n_power_units} power units, "
        f"{days} day(s) x {loads_per_day} loads (rng_seed={rng_seed})."
    )
    return organization_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=1, help="Number of days of loads to seed (Milestone 5 replay uses 7)")
    parser.add_argument("--loads-per-day", type=int, default=LOADS_PER_DAY_DEFAULT)
    parser.add_argument("--rng-seed", type=int, default=42)
    parser.add_argument("--power-units", type=int, default=N_POWER_UNITS, help="Fleet size (Milestone 4's latency gate uses 150)")
    parser.add_argument(
        "--organization-name", type=str, default=DEFAULT_ORGANIZATION_NAME,
        help="Tenant to seed into; created if it doesn't exist yet (multi-tenancy design spec)",
    )
    args = parser.parse_args()
    run(
        days=args.days, loads_per_day=args.loads_per_day, rng_seed=args.rng_seed, n_power_units=args.power_units,
        organization_name=args.organization_name,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/pytest.exe tests/seed/test_generate.py -v`
Expected: PASS (all 5 tests).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/seed/generate.py tests/seed/
git commit -m "feat: thread organization_id through the seed generator, add get_or_create_organization"
```

---

## Task 3: Thread `organization_id` through `solver/supply.py`

**Files:**
- Modify: `src/dispatch/solver/supply.py`
- Modify: `tests/solver/test_supply_demand.py`
- Test: `tests/solver/test_supply_demand.py`

**Interfaces:**
- Consumes: `PowerUnit`, `Driver`, `Trailer`, `Assignment`, `AssignmentStop`, `Stop` (all now carry `organization_id`, Task 1).
- Produces: `build_supply(session: Session, organization_id: int, now: datetime, horizon_end: datetime) -> list[SupplyUnit]` — consumed by Task 5 (`cycle.py`) and Task 11 (`scripts/solver_latency_benchmark.py`).

- [ ] **Step 1: Write the new cross-tenant-leak test (fails — `build_supply` doesn't accept `organization_id` yet)**

Replace the full contents of `tests/solver/test_supply_demand.py` with:

```python
"""build_supply / build_demand against a real (SQLite-backed) session — the
DB-touching half of Milestone 4, as opposed to feasibility.py/matching.py's
pure in-memory tests."""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType, LoadStatus, SleeperSplitState, StopType
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.solver.demand import build_demand
from dispatch.solver.supply import build_supply

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id, hazmat=False):
    driver = Driver(
        organization_id=organization_id,
        cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=["HAZMAT"] if hazmat else [],
        target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=44.9, current_lon=-93.2)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id,
        driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def test_build_supply_returns_a_unit_with_its_drivers_clock_and_current_location(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)

    supply_units = build_supply(sqlite_session, org_id, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert len(supply_units) == 1
    su = supply_units[0]
    assert su.power_unit_id == unit.id
    assert su.free_at == NOW
    assert su.crew_clocks[0].drive_seconds_remaining == 11 * 3600
    assert su.crew_drivers[0].driver_id == driver.id


def test_build_supply_skips_power_units_with_no_trailer(sqlite_session, org_id):
    driver = Driver(organization_id=org_id, cdl_number="CDL-X", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500)
    tractor = Tractor(organization_id=org_id, unit_number="T-X", cost_per_mile_cents=65)
    sqlite_session.add_all([driver, tractor])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=org_id, tractor_id=tractor.id, trailer_id=None, driver_ids=[driver.id], effective_from=NOW)
    sqlite_session.add(unit)
    sqlite_session.commit()

    supply_units = build_supply(sqlite_session, org_id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert supply_units == []


def test_build_supply_never_returns_a_power_unit_belonging_to_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    unit_a, _ = _make_power_unit(sqlite_session, org_a)
    unit_b, _ = _make_power_unit(sqlite_session, org_b)

    supply_a = build_supply(sqlite_session, org_a, now=NOW, horizon_end=NOW + timedelta(hours=12))

    power_unit_ids = {su.power_unit_id for su in supply_a}
    assert power_unit_ids == {unit_a.id}
    assert unit_b.id not in power_unit_ids


def _make_load(session, organization_id, window_start, status=LoadStatus.NEW):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(
        organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2,
        appointment_type=AppointmentType.WINDOW, window_start=window_start, window_end=window_start + timedelta(hours=2),
        service_time_minutes=30, weight_lb=20000,
    ))
    session.add(Stop(
        organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=41.8, lon=-87.6,
        appointment_type=AppointmentType.WINDOW, window_start=window_start + timedelta(hours=8), window_end=window_start + timedelta(hours=10),
        service_time_minutes=30, weight_lb=20000,
    ))
    session.commit()
    return load


def test_build_demand_returns_loads_with_pickup_inside_the_horizon(sqlite_session, org_id):
    load = _make_load(sqlite_session, org_id, window_start=NOW + timedelta(hours=5))

    demand = build_demand(sqlite_session, org_id, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert len(demand) == 1
    assert demand[0].load_id == load.id
    assert len(demand[0].stops) == 2
    assert demand[0].purchased_transport_cost_cents == round(150_000 * 1.15)


def test_build_demand_excludes_loads_with_pickup_outside_the_horizon(sqlite_session, org_id):
    _make_load(sqlite_session, org_id, window_start=NOW + timedelta(hours=20))

    demand = build_demand(sqlite_session, org_id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert demand == []


def test_build_demand_excludes_loads_not_in_new_status(sqlite_session, org_id):
    _make_load(sqlite_session, org_id, window_start=NOW + timedelta(hours=5), status=LoadStatus.CANCELLED)

    demand = build_demand(sqlite_session, org_id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert demand == []


def test_build_demand_never_returns_a_load_belonging_to_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    load_a = _make_load(sqlite_session, org_a, window_start=NOW + timedelta(hours=5))
    _make_load(sqlite_session, org_b, window_start=NOW + timedelta(hours=5))

    demand_a = build_demand(sqlite_session, org_a, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert {dl.load_id for dl in demand_a} == {load_a.id}
```

(This rewrite also covers Task 4's tests — `build_demand`'s cross-tenant test is included here since both builders share this test file. Task 4 below implements `build_demand` itself.)

- [ ] **Step 2: Run to verify the supply tests fail**

Run: `.venv/Scripts/pytest.exe tests/solver/test_supply_demand.py -k build_supply -v`
Expected: FAIL — `TypeError: build_supply() takes 3 positional arguments but 4 were given` (or similar — the function doesn't accept `organization_id` yet).

- [ ] **Step 3: Implement `organization_id` threading in `supply.py`**

Replace the full contents of `src/dispatch/solver/supply.py` with:

```python
"""Supply builder (architecture §2, §6.2): every power unit whose projected
free time falls inside the planning horizon, with its projected free
location and clock state — never filtered on `status = 'AVAILABLE'`
(invariant 6).

Simplification: a power unit's HOS clock is read from `hos_clocks` as-is
(trusted fresh from the ELD, per architecture §4.3) rather than dead-reckoned
forward from `as_of` to `now`. Building the staleness/dead-reckoning
machinery §4.3 describes is a real production concern but out of scope for
this MVP milestone (see docs/DECISIONS.md).

Multi-tenant: every query here is filtered by organization_id, including the
secondary lookups inside _project_free_state — not because a cross-tenant
leak is reachable through a valid power_unit_id (it isn't, since power units
are already org-scoped by the caller), but because the multi-tenancy design
spec's whole premise is that no query is exempt from the filter, as insurance
against a future bug that passes an untrusted id through.
"""
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.assets import Driver, PowerUnit, Trailer
from dispatch.db.models.assignments import Assignment, AssignmentStop
from dispatch.db.models.enums import AssignmentState
from dispatch.db.models.hos import HosClock as HosClockRow
from dispatch.hos.clock import HosClock
from dispatch.hos.types import LatLon
from dispatch.solver.types import DriverProfile, SupplyUnit

_ACTIVE_ASSIGNMENT_STATES = (
    AssignmentState.TENTATIVE,
    AssignmentState.OFFERED,
    AssignmentState.COMMITTED,
    AssignmentState.EN_ROUTE,
)


def _to_domain_clock(row: HosClockRow) -> HosClock:
    return HosClock(
        drive_seconds_remaining=row.drive_seconds_remaining,
        window_seconds_remaining=row.window_seconds_remaining,
        seconds_until_break_required=row.seconds_until_break_required,
        cycle_seconds_remaining=row.cycle_seconds_remaining,
        sleeper_split_state=row.sleeper_split_state,
        current_duty_status=row.current_duty_status,
        as_of=row.as_of,
    )


def build_supply(session: Session, organization_id: int, now: datetime, horizon_end: datetime) -> list[SupplyUnit]:
    power_units = session.scalars(
        select(PowerUnit).where(PowerUnit.organization_id == organization_id)
    ).all()
    hos_by_driver = {
        row.driver_id: row
        for row in session.scalars(
            select(HosClockRow).where(HosClockRow.organization_id == organization_id)
        ).all()
    }
    drivers_by_id = {
        row.id: row
        for row in session.scalars(select(Driver).where(Driver.organization_id == organization_id)).all()
    }
    trailers_by_id = {
        row.id: row
        for row in session.scalars(select(Trailer).where(Trailer.organization_id == organization_id)).all()
    }

    supply_units: list[SupplyUnit] = []
    for pu in power_units:
        trailer = trailers_by_id.get(pu.trailer_id)
        if trailer is None:
            continue  # no trailer attached — not a usable unit of supply right now

        free_at, free_location = _project_free_state(session, pu, now, organization_id)
        if free_at > horizon_end:
            continue

        crew_clocks = []
        crew_drivers = []
        for driver_id in pu.driver_ids:
            hos_row = hos_by_driver.get(driver_id)
            driver_row = drivers_by_id.get(driver_id)
            if hos_row is None or driver_row is None:
                continue
            crew_clocks.append(_to_domain_clock(hos_row))
            crew_drivers.append(
                DriverProfile(
                    driver_id=driver_id,
                    endorsements=list(driver_row.endorsements or []),
                    pay_type=driver_row.pay_type,
                    pay_rate_cents=driver_row.pay_rate_cents,
                    home_time_promised_by=driver_row.home_time_promised_by,
                    current_week_miles=0,  # TODO(Milestone 5+): derive from assignment history
                    target_weekly_miles=driver_row.target_weekly_miles,
                )
            )
        if not crew_clocks:
            continue

        supply_units.append(
            SupplyUnit(
                power_unit_id=pu.id,
                cost_per_mile_cents=_tractor_cost_per_mile(session, pu.tractor_id, organization_id),
                equipment_type=trailer.equipment_type,
                trailer_length_ft=trailer.length_ft,
                trailer_max_weight_lb=trailer.max_weight_lb,
                trailer_temp_min_f=trailer.temp_min_f,
                trailer_temp_max_f=trailer.temp_max_f,
                crew_clocks=crew_clocks,
                crew_drivers=crew_drivers,
                free_at=free_at,
                free_location=free_location,
            )
        )
    return supply_units


def _tractor_cost_per_mile(session: Session, tractor_id: int, organization_id: int) -> int:
    from dispatch.db.models.assets import Tractor

    tractor = session.scalar(
        select(Tractor).where(Tractor.id == tractor_id, Tractor.organization_id == organization_id)
    )
    return tractor.cost_per_mile_cents if tractor is not None else 65


def _project_free_state(
    session: Session, power_unit: PowerUnit, now: datetime, organization_id: int
) -> tuple[datetime, LatLon]:
    """If this unit has an active (not yet completed/cancelled) assignment,
    it's supply as of that trip's last planned stop — otherwise it's supply
    right now, wherever its trailer currently sits."""
    active = session.scalars(
        select(Assignment)
        .where(Assignment.power_unit_id == power_unit.id)
        .where(Assignment.organization_id == organization_id)
        .where(Assignment.state.in_(_ACTIVE_ASSIGNMENT_STATES))
        .order_by(Assignment.created_at.desc())
    ).first()

    if active is not None:
        last_stop = session.scalars(
            select(AssignmentStop)
            .where(AssignmentStop.assignment_id == active.id)
            .where(AssignmentStop.organization_id == organization_id)
            .order_by(AssignmentStop.planned_departure.desc())
        ).first()
        if last_stop is not None:
            from dispatch.db.models.loads import Stop

            stop = session.scalar(
                select(Stop).where(Stop.id == last_stop.stop_id, Stop.organization_id == organization_id)
            )
            return last_stop.planned_departure, LatLon(stop.lat, stop.lon)

    trailer = session.scalar(
        select(Trailer).where(Trailer.id == power_unit.trailer_id, Trailer.organization_id == organization_id)
    )
    location = LatLon(trailer.current_lat, trailer.current_lon) if trailer.current_lat is not None else LatLon(0.0, 0.0)
    return now, location
```

- [ ] **Step 4: Run to verify the supply tests pass**

Run: `.venv/Scripts/pytest.exe tests/solver/test_supply_demand.py -k build_supply -v`
Expected: PASS (3 tests: returns-a-unit, skips-no-trailer, never-returns-another-organization).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/solver/supply.py tests/solver/test_supply_demand.py
git commit -m "feat: thread organization_id through build_supply"
```

---

## Task 4: Thread `organization_id` through `solver/demand.py`

**Files:**
- Modify: `src/dispatch/solver/demand.py`
- Test: `tests/solver/test_supply_demand.py` (already updated in Task 3 — this task only changes the source)

**Interfaces:**
- Consumes: `Load`, `LoadRequirement`, `Stop` (all now carry `organization_id`, Task 1).
- Produces: `build_demand(session: Session, organization_id: int, now: datetime, horizon_end: datetime, uncovered_cost_fallback_pct_of_revenue: int = 115) -> list[DemandLoad]` — consumed by Task 5 (`cycle.py`) and Task 11 (`scripts/solver_latency_benchmark.py`).

- [ ] **Step 1: Run to verify the demand tests fail**

Run: `.venv/Scripts/pytest.exe tests/solver/test_supply_demand.py -k build_demand -v`
Expected: FAIL — `TypeError: build_demand() takes from 3 to 4 positional arguments but 5 were given` (Task 3 already rewrote the test file to call the new signature; the source hasn't caught up yet).

- [ ] **Step 2: Implement `organization_id` threading in `demand.py`**

Replace the full contents of `src/dispatch/solver/demand.py` with:

```python
"""Demand builder (architecture §2): loads needing coverage in the horizon —
status NEW with a first-stop pickup window that opens before the horizon ends.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.enums import LoadStatus
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.hos.types import LatLon
from dispatch.solver.types import DemandLoad, StopInfo


def build_demand(
    session: Session, organization_id: int, now: datetime, horizon_end: datetime,
    uncovered_cost_fallback_pct_of_revenue: int = 115,
) -> list[DemandLoad]:
    """`uncovered_cost_fallback_pct_of_revenue` mirrors
    Settings.uncovered_load_cost_fallback_pct_of_revenue — passed explicitly
    rather than imported, so this module's only coupling is to the DB
    session, not to global config."""
    loads = session.scalars(
        select(Load).where(Load.organization_id == organization_id, Load.status == LoadStatus.NEW)
    ).all()
    if not loads:
        return []

    load_ids = [load.id for load in loads]
    requirements_by_load = {
        req.load_id: req
        for req in session.scalars(
            select(LoadRequirement).where(
                LoadRequirement.load_id.in_(load_ids), LoadRequirement.organization_id == organization_id
            )
        )
    }
    stops_by_load: dict[int, list[Stop]] = {}
    for stop in session.scalars(
        select(Stop)
        .where(Stop.load_id.in_(load_ids), Stop.organization_id == organization_id)
        .order_by(Stop.load_id, Stop.sequence)
    ):
        stops_by_load.setdefault(stop.load_id, []).append(stop)

    demand_loads: list[DemandLoad] = []
    for load in loads:
        requirement = requirements_by_load.get(load.id)
        stops = stops_by_load.get(load.id)
        if requirement is None or not stops:
            continue
        if stops[0].window_start > horizon_end:
            continue  # pickup doesn't open until after this cycle's horizon

        demand_loads.append(
            DemandLoad(
                load_id=load.id,
                revenue_cents=load.revenue_cents,
                purchased_transport_cost_cents=(
                    load.purchased_transport_cost_cents
                    if load.purchased_transport_cost_cents is not None
                    else round(load.revenue_cents * uncovered_cost_fallback_pct_of_revenue / 100)
                ),
                equipment_type=requirement.equipment_type,
                min_length_ft=requirement.min_length_ft,
                max_weight_lb=requirement.max_weight_lb,
                required_endorsements=list(requirement.required_endorsements or []),
                team_required=requirement.team_required,
                temp_f=requirement.temp_f,
                stops=[
                    StopInfo(
                        stop_id=s.id,
                        location=LatLon(s.lat, s.lon),
                        appointment_type=s.appointment_type,
                        window_start=s.window_start,
                        window_end=s.window_end,
                        service_time_seconds=s.service_time_minutes * 60,
                        weight_lb=s.weight_lb,
                    )
                    for s in stops
                ],
            )
        )
    return demand_loads
```

- [ ] **Step 3: Run to verify all of `test_supply_demand.py` passes**

Run: `.venv/Scripts/pytest.exe tests/solver/test_supply_demand.py -v`
Expected: PASS (all 8 tests — supply and demand together).

- [ ] **Step 4: Commit**

```bash
git add src/dispatch/solver/demand.py
git commit -m "feat: thread organization_id through build_demand"
```

---

## Task 5: Thread `organization_id` through `solver/cycle.py`

**Files:**
- Modify: `src/dispatch/solver/cycle.py`
- Modify: `tests/solver/test_cycle.py`
- Test: `tests/solver/test_cycle.py`

**Interfaces:**
- Consumes: `build_supply(session, organization_id, now, horizon_end)` (Task 3), `build_demand(session, organization_id, now, horizon_end, ...)` (Task 4), `DispatchRun`, `DispatchDecision`, `Assignment` (all now carry `organization_id`, Task 1).
- Produces: `run_dispatch_cycle(session: Session, organization_id: int, route_provider: RouteProvider, now: datetime, horizon_hours=12, weights=None, home_time_hard_cutoff_hours=24, mode=DispatchRunMode.SHADOW, max_workers=1) -> CycleResult` — consumed by Task 9 (`replay.py`) and Task 10 (`runner.py`). `CostWeights` stays a plain, non-tenant-scoped parameter (resolved open question — global for now).

- [ ] **Step 1: Write the new cross-tenant test and update the existing tests (fails — `run_dispatch_cycle` doesn't accept `organization_id` yet)**

Replace the full contents of `tests/solver/test_cycle.py` with:

```python
"""run_dispatch_cycle: the full loop wired end to end against a real
(SQLite-backed) session — supply + demand builders, feasibility+cost for
every pair, min-cost flow, and persistence to dispatch_runs/dispatch_decisions
plus TENTATIVE assignments. Shadow mode: nothing operational is ever touched.
"""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import (
    AppointmentType, AssignmentState, DispatchRunMode, DriverPayType, DriverStatus,
    DutyStatus, EquipmentType, LoadStatus, SleeperSplitState, StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.routing.stub import StubRouteProvider
from dispatch.solver.cycle import run_dispatch_cycle

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id,
        cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
        target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=lat, current_lon=lon)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id,
        driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    return unit


def _make_load(session, organization_id, lat, lon, revenue_cents=150_000):
    facility = Facility(organization_id=organization_id, name="Test", lat=lat, lon=lon)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=LoadStatus.NEW, revenue_cents=revenue_cents, purchased_transport_cost_cents=round(revenue_cents * 1.15), created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_run_dispatch_cycle_persists_a_run_decisions_and_tentative_assignments(sqlite_session, org_id):
    unit = _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    load = _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.organization_id == org_id
    assert run.mode == DispatchRunMode.SHADOW
    assert run.n_units == 1
    assert run.n_loads == 1

    decisions = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).all()
    assert len(decisions) == 1  # exactly one (unit, load) pair was considered
    assert decisions[0].feasible is True
    assert decisions[0].chosen is True
    assert decisions[0].cost_breakdown is not None
    assert decisions[0].organization_id == org_id

    assignments = sqlite_session.query(Assignment).all()
    assert len(assignments) == 1
    assert assignments[0].load_id == load.id
    assert assignments[0].power_unit_id == unit.id
    assert assignments[0].state == AssignmentState.TENTATIVE
    assert assignments[0].created_by == "SOLVER"
    assert assignments[0].organization_id == org_id

    assert result.assignments == {load.id: unit.id}


def test_run_dispatch_cycle_logs_infeasible_pairs_too_not_just_chosen_ones(sqlite_session, org_id):
    """Invariant 4: every considered pair is logged, feasible or not."""
    _make_power_unit(sqlite_session, org_id, 44.98, -93.27)  # dry van
    hazmat_load = _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.flush()
    # Make the load require an endorsement nothing in the fleet has.
    req = sqlite_session.query(LoadRequirement).filter_by(load_id=hazmat_load.id).one()
    req.required_endorsements = ["HAZMAT"]
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12)

    decisions = sqlite_session.query(DispatchDecision).all()
    assert len(decisions) == 1
    assert decisions[0].feasible is False
    assert decisions[0].infeasibility_reason.value == "ENDORSEMENT"
    assert result.assignments == {}


def test_run_dispatch_cycle_never_creates_assignments_or_decisions_for_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    _make_power_unit(sqlite_session, org_a, 44.98, -93.27)
    _make_load(sqlite_session, org_a, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b, 44.98, -93.27)
    _make_load(sqlite_session, org_b, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_a, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.n_units == 1  # only org A's power unit, not org B's
    assert run.n_loads == 1  # only org A's load, not org B's

    decisions = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).all()
    assert all(d.organization_id == org_a for d in decisions)

    assignments_a = sqlite_session.query(Assignment).filter_by(organization_id=org_a).all()
    assert len(assignments_a) == 1
    assignments_b = sqlite_session.query(Assignment).filter_by(organization_id=org_b).all()
    assert assignments_b == []
```

- [ ] **Step 2: Run to verify the tests fail**

Run: `.venv/Scripts/pytest.exe tests/solver/test_cycle.py -v`
Expected: FAIL — `TypeError: run_dispatch_cycle() got multiple values for argument 'now'` or similar (the function doesn't accept `organization_id` as the 2nd positional argument yet).

- [ ] **Step 3: Implement `organization_id` threading in `cycle.py`**

Replace the full contents of `src/dispatch/solver/cycle.py` with:

```python
"""The dispatch cycle (architecture §2): supply + demand -> feasibility/cost
for every pair -> min-cost flow -> log everything. Read-only with respect to
operations (invariant 7) — writes only dispatch_runs/dispatch_decisions and
TENTATIVE assignments, which nothing operational acts on; shadow mode changes
nothing else.

Plan stability (§6.3) and holds (§7) are explicitly out of scope for the MVP:
nothing here is ever committed, so nothing can churn.
TODO(v1): plan-stability switching penalty for COMMITTED assignments, §6.3.
TODO(v1): TTL holds + reaper + idempotency keys for OFFERED assignments, §7.
"""
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.assignments import Assignment
from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import AssignmentState, DispatchRunMode
from dispatch.routing.provider import RouteProvider
from dispatch.solver.demand import build_demand
from dispatch.solver.feasibility import build_internal_trip_stops
from dispatch.solver.matching import solve_assignment
from dispatch.solver.parallel import evaluate_all_pairs
from dispatch.solver.supply import build_supply


@dataclass(frozen=True)
class CycleResult:
    run_id: int
    n_units: int
    n_loads: int
    solver_ms: int
    total_cost_cents: int
    assignments: dict[int, int]  # load_id -> power_unit_id


def run_dispatch_cycle(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    now: datetime,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
    home_time_hard_cutoff_hours: int = 24,
    mode: DispatchRunMode = DispatchRunMode.SHADOW,
    max_workers: int = 1,
) -> CycleResult:
    weights = weights or CostWeights()
    horizon_end = now + timedelta(hours=horizon_hours)

    supply_units = build_supply(session, organization_id, now, horizon_end)
    demand_loads = build_demand(session, organization_id, now, horizon_end)

    start = time.perf_counter()

    # Each load's own internal (non-deadhead) legs don't depend on which
    # truck is being considered — computed once per load here rather than
    # once per (truck, load) pair inside evaluate_pair (see
    # build_internal_trip_stops' docstring; this is what keeps 150x500
    # pairs under the latency gate instead of repeating ~150x redundant work).
    internal_stops_by_load = {dl.load_id: build_internal_trip_stops(dl, route_provider) for dl in demand_loads}

    evaluations = evaluate_all_pairs(
        supply_units, demand_loads, internal_stops_by_load, route_provider, weights, now,
        home_time_hard_cutoff_hours, max_workers=max_workers,
    )

    pair_costs = {(e.power_unit_id, e.load_id): e.cost_cents for e in evaluations if e.feasible}
    uncovered_costs = {dl.load_id: dl.purchased_transport_cost_cents for dl in demand_loads}

    result = solve_assignment(
        supply_ids=[su.power_unit_id for su in supply_units],
        demand_ids=[dl.load_id for dl in demand_loads],
        pair_costs_cents=pair_costs,
        uncovered_cost_cents=uncovered_costs,
    )

    solver_ms = round((time.perf_counter() - start) * 1000)

    run = DispatchRun(
        organization_id=organization_id, ran_at=now, horizon_end=horizon_end, n_units=len(supply_units),
        n_loads=len(demand_loads), solver_ms=solver_ms, total_cost_cents=result.total_cost_cents, mode=mode,
    )
    session.add(run)
    session.flush()

    chosen_pairs = {(pu_id, load_id) for load_id, pu_id in result.assignments.items()}
    for e in evaluations:
        session.add(
            DispatchDecision(
                organization_id=organization_id, run_id=run.id, load_id=e.load_id, power_unit_id=e.power_unit_id,
                feasible=e.feasible, infeasibility_reason=e.infeasibility_reason, cost_cents=e.cost_cents,
                cost_breakdown=e.cost_breakdown, chosen=(e.power_unit_id, e.load_id) in chosen_pairs,
                deadhead_miles=e.deadhead_miles, loaded_miles=e.loaded_miles,
            )
        )

    for load_id, power_unit_id in result.assignments.items():
        pair_cost = pair_costs[(power_unit_id, load_id)]
        session.add(
            Assignment(
                organization_id=organization_id, load_id=load_id, power_unit_id=power_unit_id,
                state=AssignmentState.TENTATIVE, planned_cost_cents=pair_cost, created_by="SOLVER", created_at=now,
            )
        )

    session.commit()

    return CycleResult(
        run_id=run.id, n_units=len(supply_units), n_loads=len(demand_loads), solver_ms=solver_ms,
        total_cost_cents=result.total_cost_cents, assignments=dict(result.assignments),
    )
```

- [ ] **Step 4: Run to verify the tests pass**

Run: `.venv/Scripts/pytest.exe tests/solver/test_cycle.py -v`
Expected: PASS (all 3 tests).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/solver/cycle.py tests/solver/test_cycle.py
git commit -m "feat: thread organization_id through run_dispatch_cycle"
```

---

## Task 6: Thread `organization_id` through `shadow/overrides.py`

**Files:**
- Modify: `src/dispatch/shadow/overrides.py`
- Modify: `tests/shadow/test_report_and_overrides.py`
- Test: `tests/shadow/test_report_and_overrides.py`

**Interfaces:**
- Consumes: `DispatcherOverride` (now carries `organization_id`, Task 1).
- Produces: `import_overrides_csv(session: Session, organization_id: int, csv_path: str, now: datetime) -> int` — consumed by Task 11 (`scripts/shadow_replay_demo.py`).

- [ ] **Step 1: Rewrite the test file for the new signature (fails — old call sites don't pass `organization_id`)**

Replace the full contents of `tests/shadow/test_report_and_overrides.py` with:

```python
"""Overrides CSV ingest + disagreement report — Milestone 5's gate."""
import csv
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.report import build_disagreement_report

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_run(session, organization_id):
    run = DispatchRun(organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=2, n_loads=1, solver_ms=5, total_cost_cents=0, mode=DispatchRunMode.SHADOW)
    session.add(run)
    session.flush()
    return run


def test_import_overrides_csv_reads_rows_with_blank_fields_as_none(sqlite_session, org_id, tmp_path):
    run = _make_run(sqlite_session, org_id)
    csv_path = tmp_path / "overrides.csv"
    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["run_id", "load_id", "solver_unit_id", "human_unit_id", "reason_code", "notes"])
        writer.writerow([run.id, 1, 7, 12, "CUSTOMER_PREFERENCE", "customer refuses truck 7"])
        writer.writerow([run.id, 2, "", 9, "", ""])

    count = import_overrides_csv(sqlite_session, org_id, str(csv_path), NOW)

    assert count == 2
    from dispatch.db.models.audit import DispatcherOverride
    rows = sqlite_session.query(DispatcherOverride).order_by(DispatcherOverride.load_id).all()
    assert rows[0].solver_unit_id == 7 and rows[0].human_unit_id == 12
    assert rows[1].solver_unit_id is None and rows[1].human_unit_id == 9
    assert all(r.organization_id == org_id for r in rows)


def test_disagreement_report_prices_a_cheaper_human_choice_as_a_missing_constraint(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=12, feasible=True, cost_cents=30000, cost_breakdown={"x": 30000}, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_id, run.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org_id, run.id)

    assert len(report) == 1
    row = report[0]
    assert row.dollar_delta_cents == 30000 - 50000
    assert "cheaper" in row.solver_reason


def test_disagreement_report_flags_infeasible_human_choice(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=12, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, cost_cents=None, cost_breakdown=None, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_id, run.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org_id, run.id)

    assert report[0].human_cost_cents is None
    assert "infeasible" in report[0].solver_reason
    assert "ENDORSEMENT" in report[0].solver_reason


def test_disagreement_report_returns_nothing_when_organization_id_does_not_match_the_run(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run_a = _make_run(sqlite_session, org_a)
    sqlite_session.add(DispatchDecision(organization_id=org_a, run_id=run_a.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org_a, run_id=run_a.id, load_id=1, power_unit_id=12, feasible=True, cost_cents=30000, cost_breakdown={"x": 30000}, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_a, run_a.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report_wrong_org = build_disagreement_report(sqlite_session, org_b, run_a.id)
    report_right_org = build_disagreement_report(sqlite_session, org_a, run_a.id)

    assert report_wrong_org == []
    assert len(report_right_org) == 1


def csv_row_override(session, organization_id, run_id, load_id, solver_unit_id, human_unit_id):
    from dispatch.db.models.audit import DispatcherOverride
    session.add(DispatcherOverride(organization_id=organization_id, run_id=run_id, load_id=load_id, solver_unit_id=solver_unit_id, human_unit_id=human_unit_id, reason_code="TEST", notes=None, created_at=NOW))
    session.commit()
```

(This rewrite also covers Task 7's tests — `build_disagreement_report`'s tests live in the same file. Task 7 below implements `build_disagreement_report` itself.)

- [ ] **Step 2: Run to verify the overrides tests fail**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_report_and_overrides.py -k import_overrides -v`
Expected: FAIL — `TypeError: import_overrides_csv() takes 3 positional arguments but 4 were given`.

- [ ] **Step 3: Implement `organization_id` threading in `overrides.py`**

Replace the full contents of `src/dispatch/shadow/overrides.py` with:

```python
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
```

- [ ] **Step 4: Run to verify the overrides tests pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_report_and_overrides.py -k import_overrides -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/overrides.py tests/shadow/test_report_and_overrides.py
git commit -m "feat: thread organization_id through import_overrides_csv"
```

---

## Task 7: Thread `organization_id` through `shadow/report.py`

**Files:**
- Modify: `src/dispatch/shadow/report.py`
- Test: `tests/shadow/test_report_and_overrides.py` (already updated in Task 6 — this task only changes the source)

**Interfaces:**
- Consumes: `DispatchDecision`, `DispatcherOverride` (both now carry `organization_id`, Task 1).
- Produces: `build_disagreement_report(session: Session, organization_id: int, run_id: int) -> list[DisagreementRow]` — consumed by Task 11 (`scripts/shadow_replay_demo.py`). `DisagreementRow` itself is unchanged.

- [ ] **Step 1: Run to verify the report tests fail**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_report_and_overrides.py -k disagreement -v`
Expected: FAIL — `TypeError: build_disagreement_report() takes 2 positional arguments but 3 were given` (Task 6 already rewrote the test file to call the new signature; the source hasn't caught up yet).

- [ ] **Step 2: Implement `organization_id` threading in `report.py`**

Replace the full contents of `src/dispatch/shadow/report.py` with:

```python
"""Daily disagreement report (Milestone 5 gate): for every logged dispatcher
override, compare the solver's chosen pairing against the human's actual
pick, with the dollar delta and the solver's stated reason for the
disagreement. This is the highest-value output of shadow mode (architecture
§12) — most early disagreements are expected to be missing constraints, not
genuine solver wins.
"""
from dataclasses import dataclass

from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchDecision
from dispatch.db.models.assignments import Assignment  # noqa: F401 — kept for future joins


@dataclass(frozen=True)
class DisagreementRow:
    load_id: int
    solver_unit_id: int | None
    human_unit_id: int | None
    solver_cost_cents: int | None
    human_cost_cents: int | None  # None if the solver never evaluated this pairing as feasible
    dollar_delta_cents: int | None  # human - solver; None if human_cost is unknown
    solver_reason: str
    reason_code: str | None
    notes: str | None


def _decision(session: Session, organization_id: int, run_id: int, load_id: int, power_unit_id: int) -> DispatchDecision | None:
    return (
        session.query(DispatchDecision)
        .filter_by(organization_id=organization_id, run_id=run_id, load_id=load_id, power_unit_id=power_unit_id)
        .first()
    )


def build_disagreement_report(session: Session, organization_id: int, run_id: int) -> list[DisagreementRow]:
    from dispatch.db.models.audit import DispatcherOverride

    rows: list[DisagreementRow] = []
    overrides = session.query(DispatcherOverride).filter_by(organization_id=organization_id, run_id=run_id).all()

    for o in overrides:
        solver_decision = (
            session.query(DispatchDecision)
            .filter_by(organization_id=organization_id, run_id=run_id, load_id=o.load_id, chosen=True)
            .first()
        )
        human_decision = (
            _decision(session, organization_id, run_id, o.load_id, o.human_unit_id) if o.human_unit_id is not None else None
        )

        solver_cost = solver_decision.cost_cents if solver_decision else None
        human_cost = human_decision.cost_cents if (human_decision and human_decision.feasible) else None
        delta = (human_cost - solver_cost) if (human_cost is not None and solver_cost is not None) else None

        if o.human_unit_id is None:
            solver_reason = "dispatcher left the load uncovered"
        elif human_decision is None:
            solver_reason = "solver never evaluated the human's chosen unit for this load this run"
        elif not human_decision.feasible:
            solver_reason = f"human's choice was infeasible per the solver: {human_decision.infeasibility_reason.value}"
        elif delta is not None and delta > 0:
            solver_reason = "feasible alternative; solver's pick was cheaper"
        elif delta is not None and delta < 0:
            solver_reason = "feasible alternative; human's pick was actually cheaper (likely a missing cost-model constraint)"
        else:
            solver_reason = "feasible alternative; equal cost"

        rows.append(
            DisagreementRow(
                load_id=o.load_id,
                solver_unit_id=o.solver_unit_id,
                human_unit_id=o.human_unit_id,
                solver_cost_cents=solver_cost,
                human_cost_cents=human_cost,
                dollar_delta_cents=delta,
                solver_reason=solver_reason,
                reason_code=o.reason_code,
                notes=o.notes,
            )
        )
    return rows
```

- [ ] **Step 3: Run to verify the full file passes**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_report_and_overrides.py -v`
Expected: PASS (all 5 tests).

- [ ] **Step 4: Commit**

```bash
git add src/dispatch/shadow/report.py
git commit -m "feat: thread organization_id through build_disagreement_report"
```

---

## Task 8: Thread `organization_id` through `shadow/metrics.py`

**Files:**
- Modify: `src/dispatch/shadow/metrics.py`
- Modify: `tests/shadow/test_metrics.py`
- Test: `tests/shadow/test_metrics.py`

**Interfaces:**
- Consumes: `DispatchDecision`, `DispatchRun` (both now carry `organization_id`, Task 1).
- Produces: `infeasibility_rate_by_reason`, `coverage_rate`, `projected_empty_mile_pct`, `solver_latency_ms`, `build_run_metrics` — each now `(session: Session, organization_id: int, run_id: int) -> ...`. `RunMetrics` itself is unchanged. Consumed by Task 11 (`scripts/shadow_replay_demo.py`).

- [ ] **Step 1: Rewrite the test file for the new signatures (fails — old call sites don't pass `organization_id`)**

Replace the full contents of `tests/shadow/test_metrics.py` with:

```python
"""Architecture §12 reporting metrics: infeasibility rate by reason,
coverage rate, projected empty-mile %, solver latency."""
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason
from dispatch.shadow.metrics import (
    build_run_metrics,
    coverage_rate,
    infeasibility_rate_by_reason,
    projected_empty_mile_pct,
    solver_latency_ms,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_run(session, organization_id, n_units=2, n_loads=2, solver_ms=42):
    run = DispatchRun(
        organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=n_units, n_loads=n_loads,
        solver_ms=solver_ms, total_cost_cents=0, mode=DispatchRunMode.SHADOW,
    )
    session.add(run)
    session.flush()
    return run


def test_infeasibility_rate_by_reason_groups_and_normalizes_by_total_decisions(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    session = sqlite_session
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True))
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=2, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=2, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=2, power_unit_id=2, feasible=False, infeasibility_reason=InfeasibilityReason.WEIGHT_LENGTH, chosen=False))
    session.commit()

    rates = infeasibility_rate_by_reason(session, org_id, run.id)

    assert rates == {"ENDORSEMENT": 2 / 4, "WEIGHT_LENGTH": 1 / 4}


def test_infeasibility_rate_is_empty_when_no_decisions_logged(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    assert infeasibility_rate_by_reason(sqlite_session, org_id, run.id) == {}


def test_coverage_rate_is_distinct_covered_loads_over_total_loads_on_the_run(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id, n_loads=2)
    session = sqlite_session
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True))
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=2, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.commit()

    assert coverage_rate(session, org_id, run.id) == 1 / 2


def test_projected_empty_mile_pct_uses_only_chosen_decisions(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    session = sqlite_session
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=20.0, loaded_miles=80.0))
    session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=2, feasible=True, cost_cents=999, cost_breakdown={"a": 999}, chosen=False, deadhead_miles=500.0, loaded_miles=1.0))
    session.commit()

    pct = projected_empty_mile_pct(session, org_id, run.id)

    assert pct == 20.0 / 100.0  # only the chosen row counts, not the unchosen alternative


def test_projected_empty_mile_pct_is_none_when_nothing_was_chosen(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    assert projected_empty_mile_pct(sqlite_session, org_id, run.id) is None


def test_solver_latency_ms_reads_from_the_run_row(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id, solver_ms=1234)
    assert solver_latency_ms(sqlite_session, org_id, run.id) == 1234


def test_build_run_metrics_assembles_all_four(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id, n_loads=1, solver_ms=99)
    sqlite_session.add(DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=10.0, loaded_miles=90.0))
    sqlite_session.commit()

    metrics = build_run_metrics(sqlite_session, org_id, run.id)

    assert metrics.run_id == run.id
    assert metrics.coverage_rate == 1.0
    assert metrics.empty_mile_pct == 0.1
    assert metrics.solver_ms == 99
    assert metrics.infeasibility_rate_by_reason == {}


def test_metrics_are_scoped_to_the_given_organization_even_if_run_id_matches_another(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run = _make_run(sqlite_session, org_a, n_loads=1, solver_ms=99)
    sqlite_session.add(DispatchDecision(organization_id=org_a, run_id=run.id, load_id=1, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    sqlite_session.commit()

    assert solver_latency_ms(sqlite_session, org_b, run.id) is None
    assert solver_latency_ms(sqlite_session, org_a, run.id) == 99
    assert infeasibility_rate_by_reason(sqlite_session, org_b, run.id) == {}
    assert infeasibility_rate_by_reason(sqlite_session, org_a, run.id) == {"ENDORSEMENT": 1.0}
```

- [ ] **Step 2: Run to verify the tests fail**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_metrics.py -v`
Expected: FAIL — `TypeError: infeasibility_rate_by_reason() takes 2 positional arguments but 3 were given` (and similarly for the other four functions).

- [ ] **Step 3: Implement `organization_id` threading in `metrics.py`**

Replace the full contents of `src/dispatch/shadow/metrics.py` with:

```python
"""Read-only reporting for architecture §12's metrics. Implemented as query
functions rather than literal SQL VIEW objects — same information, no extra
migration, and easier to unit test; revisit as real DB views if a BI tool
needs to query them directly later.
"""
from dataclasses import dataclass

from sqlalchemy import func
from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchDecision, DispatchRun


def infeasibility_rate_by_reason(session: Session, organization_id: int, run_id: int) -> dict[str, float]:
    """The most valuable early-weeks number (architecture §12): if reasons
    cluster on one value, that tells you something concrete to go fix."""
    rows = (
        session.query(DispatchDecision.infeasibility_reason, func.count())
        .filter(
            DispatchDecision.organization_id == organization_id, DispatchDecision.run_id == run_id,
            DispatchDecision.feasible.is_(False),
        )
        .group_by(DispatchDecision.infeasibility_reason)
        .all()
    )
    total = (
        session.query(func.count())
        .filter(DispatchDecision.organization_id == organization_id, DispatchDecision.run_id == run_id)
        .scalar()
        or 0
    )
    if total == 0:
        return {}
    return {reason.value: count / total for reason, count in rows}


def coverage_rate(session: Session, organization_id: int, run_id: int) -> float:
    total_loads = (
        session.query(DispatchRun.n_loads)
        .filter(DispatchRun.organization_id == organization_id, DispatchRun.id == run_id)
        .scalar()
        or 0
    )
    if total_loads == 0:
        return 1.0
    covered = (
        session.query(func.count(func.distinct(DispatchDecision.load_id)))
        .filter(
            DispatchDecision.organization_id == organization_id, DispatchDecision.run_id == run_id,
            DispatchDecision.chosen.is_(True),
        )
        .scalar()
        or 0
    )
    return covered / total_loads


def projected_empty_mile_pct(session: Session, organization_id: int, run_id: int) -> float | None:
    chosen = (
        session.query(DispatchDecision)
        .filter_by(organization_id=organization_id, run_id=run_id, chosen=True)
        .all()
    )
    total_deadhead = sum(d.deadhead_miles or 0 for d in chosen)
    total_miles = sum((d.deadhead_miles or 0) + (d.loaded_miles or 0) for d in chosen)
    if total_miles == 0:
        return None
    return total_deadhead / total_miles


def solver_latency_ms(session: Session, organization_id: int, run_id: int) -> int | None:
    return (
        session.query(DispatchRun.solver_ms)
        .filter(DispatchRun.organization_id == organization_id, DispatchRun.id == run_id)
        .scalar()
    )


@dataclass(frozen=True)
class RunMetrics:
    run_id: int
    coverage_rate: float
    empty_mile_pct: float | None
    solver_ms: int | None
    infeasibility_rate_by_reason: dict[str, float]


def build_run_metrics(session: Session, organization_id: int, run_id: int) -> RunMetrics:
    return RunMetrics(
        run_id=run_id,
        coverage_rate=coverage_rate(session, organization_id, run_id),
        empty_mile_pct=projected_empty_mile_pct(session, organization_id, run_id),
        solver_ms=solver_latency_ms(session, organization_id, run_id),
        infeasibility_rate_by_reason=infeasibility_rate_by_reason(session, organization_id, run_id),
    )
```

- [ ] **Step 4: Run to verify the tests pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_metrics.py -v`
Expected: PASS (all 8 tests).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/metrics.py tests/shadow/test_metrics.py
git commit -m "feat: thread organization_id through shadow metrics functions"
```

---

## Task 9: Thread `organization_id` through `shadow/replay.py`

**Files:**
- Modify: `src/dispatch/shadow/replay.py`
- Modify: `tests/shadow/test_replay.py`
- Test: `tests/shadow/test_replay.py`

**Interfaces:**
- Consumes: `run_dispatch_cycle(session, organization_id, route_provider, now, ...)` (Task 5).
- Produces: `replay_day(session, organization_id, route_provider, day, cycles_per_day=1, horizon_hours=12, weights=None) -> list[CycleResult]`, `replay_week(session, organization_id, route_provider, start_day, cycles_per_day=1, horizon_hours=12, weights=None) -> list[CycleResult]` — consumed by Task 11 (`scripts/shadow_replay_demo.py`).

- [ ] **Step 1: Rewrite the test file for the new signatures and add the cross-tenant test (fails — old call sites don't pass `organization_id`)**

Replace the full contents of `tests/shadow/test_replay.py` with:

```python
"""replay_day / replay_week: reprocess historical days with the same
dispatch cycle the live runner would have executed."""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchRun
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.replay import replay_day, replay_week

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id,
        cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
        target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=lat, current_lon=lon)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id,
        driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    return unit


def _make_load(session, organization_id, lat, lon):
    facility = Facility(organization_id=organization_id, name="Test", lat=lat, lon=lon)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=LoadStatus.NEW, revenue_cents=150_000, purchased_transport_cost_cents=172_500, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_replay_day_runs_exactly_the_requested_number_of_cycles(sqlite_session, org_id):
    _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_day(sqlite_session, org_id, StubRouteProvider(), day=NOW.date(), cycles_per_day=3)

    assert len(results) == 3
    assert sqlite_session.query(DispatchRun).count() == 3
    assert all(r.n_units == 1 for r in results)


def test_replay_week_runs_seven_days_worth_of_cycles(sqlite_session, org_id):
    _make_power_unit(sqlite_session, org_id, 44.98, -93.27)
    _make_load(sqlite_session, org_id, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_week(sqlite_session, org_id, StubRouteProvider(), start_day=NOW.date(), cycles_per_day=1)

    assert len(results) == 7
    assert sqlite_session.query(DispatchRun).count() == 7
    # the seeded load's pickup window is within the first day's horizon
    assert results[0].n_loads == 1


def test_replay_day_never_mixes_in_another_organizations_fleet_or_loads(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    _make_power_unit(sqlite_session, org_a, 44.98, -93.27)
    _make_load(sqlite_session, org_a, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b, 44.98, -93.27)
    _make_load(sqlite_session, org_b, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_day(sqlite_session, org_a, StubRouteProvider(), day=NOW.date(), cycles_per_day=1)

    assert results[0].n_units == 1  # only org A's power unit
    assert results[0].n_loads == 1  # only org A's load
```

- [ ] **Step 2: Run to verify the tests fail**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_replay.py -v`
Expected: FAIL — `TypeError: replay_day() got multiple values for argument 'day'` or similar.

- [ ] **Step 3: Implement `organization_id` threading in `replay.py`**

Replace the full contents of `src/dispatch/shadow/replay.py` with:

```python
"""Replay mode (Milestone 5): reprocess a historical day (or week) from
stored state — the same dispatch cycle the live runner would have executed,
useful for backtesting the solver against days whose real dispatcher
decisions are already known.
"""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import DispatchRunMode
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import CycleResult, run_dispatch_cycle


def replay_day(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    day: date,
    cycles_per_day: int = 1,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> list[CycleResult]:
    day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    interval = timedelta(hours=24 / cycles_per_day)
    results = []
    for i in range(cycles_per_day):
        now = day_start + i * interval
        results.append(
            run_dispatch_cycle(
                session, organization_id, route_provider, now=now, horizon_hours=horizon_hours,
                weights=weights, mode=DispatchRunMode.SHADOW,
            )
        )
    return results


def replay_week(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    start_day: date,
    cycles_per_day: int = 1,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> list[CycleResult]:
    results = []
    for i in range(7):
        results.extend(
            replay_day(
                session, organization_id, route_provider, start_day + timedelta(days=i), cycles_per_day,
                horizon_hours, weights,
            )
        )
    return results
```

- [ ] **Step 4: Run to verify the tests pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_replay.py -v`
Expected: PASS (all 3 tests).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/replay.py tests/shadow/test_replay.py
git commit -m "feat: thread organization_id through replay_day and replay_week"
```

---

## Task 10: Multi-tenant `shadow/runner.py` — iterate all organizations each tick

**Files:**
- Modify: `src/dispatch/shadow/runner.py`
- Create: `tests/shadow/test_runner.py`
- Test: `tests/shadow/test_runner.py`

**Interfaces:**
- Consumes: `run_dispatch_cycle(session, organization_id, route_provider, now, ...)` (Task 5), `Organization` (Task 1).
- Produces: `run_one_tick(session_factory, route_provider, horizon_hours=12, weights=None) -> list[CycleResult]` — runs one dispatch cycle per existing organization, each in its own session, skipping (and logging, not raising) any organization whose cycle fails so one tenant's problem doesn't block the rest of the tick. `run_forever(session_factory, route_provider, interval_seconds=60, horizon_hours=12, weights=None) -> None` now just calls `run_one_tick` in a `while True` / `time.sleep` loop — this is the resolved "one process, loop over tenants" open question from the spec.

- [ ] **Step 1: Write the new tests (fail — `run_one_tick` doesn't exist yet)**

Create `tests/shadow/test_runner.py`:

```python
"""run_one_tick / run_forever: the scheduled loop iterates every organization
once per tick, each in its own session, so one tenant's cycle can't see or
affect another's, and a failing tenant doesn't block the rest of the tick."""
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import sessionmaker

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchRun
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.tenancy import Organization
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.runner import run_one_tick

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id,
        cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
        target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=lat, current_lon=lon)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id,
        driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    return unit


def _make_load(session, organization_id, lat, lon):
    facility = Facility(organization_id=organization_id, name="Test", lat=lat, lon=lon)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=LoadStatus.NEW, revenue_cents=150_000, purchased_transport_cost_cents=172_500, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_run_one_tick_runs_exactly_one_cycle_per_organization(sqlite_session):
    engine = sqlite_session.get_bind()
    session_factory = sessionmaker(bind=engine, future=True)

    org_a = Organization(name="Org A", created_at=NOW)
    org_b = Organization(name="Org B", created_at=NOW)
    sqlite_session.add_all([org_a, org_b])
    sqlite_session.flush()
    _make_power_unit(sqlite_session, org_a.id, 44.98, -93.27)
    _make_load(sqlite_session, org_a.id, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b.id, 44.98, -93.27)
    _make_load(sqlite_session, org_b.id, 44.98, -93.27)
    sqlite_session.commit()

    results = run_one_tick(session_factory, StubRouteProvider(), horizon_hours=12)

    assert len(results) == 2
    runs = sqlite_session.query(DispatchRun).order_by(DispatchRun.organization_id).all()
    assert [r.organization_id for r in runs] == [org_a.id, org_b.id]
    assert all(r.n_units == 1 and r.n_loads == 1 for r in runs)  # never sees the other tenant's fleet/loads


def test_run_one_tick_skips_a_failing_organization_and_still_runs_the_rest(sqlite_session, monkeypatch):
    engine = sqlite_session.get_bind()
    session_factory = sessionmaker(bind=engine, future=True)

    org_a = Organization(name="Org A", created_at=NOW)
    org_b = Organization(name="Org B", created_at=NOW)
    sqlite_session.add_all([org_a, org_b])
    sqlite_session.flush()
    _make_power_unit(sqlite_session, org_a.id, 44.98, -93.27)
    _make_load(sqlite_session, org_a.id, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b.id, 44.98, -93.27)
    _make_load(sqlite_session, org_b.id, 44.98, -93.27)
    sqlite_session.commit()

    import dispatch.shadow.runner as runner_module

    real_run_dispatch_cycle = runner_module.run_dispatch_cycle

    def _flaky(session, organization_id, *args, **kwargs):
        if organization_id == org_a.id:
            raise RuntimeError("simulated failure for org A")
        return real_run_dispatch_cycle(session, organization_id, *args, **kwargs)

    monkeypatch.setattr(runner_module, "run_dispatch_cycle", _flaky)

    results = run_one_tick(session_factory, StubRouteProvider(), horizon_hours=12)

    assert len(results) == 1
    assert results[0].n_units == 1  # org B's cycle still ran despite org A's failure
```

- [ ] **Step 2: Run to verify the tests fail**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_runner.py -v`
Expected: FAIL — `ImportError: cannot import name 'run_one_tick' from 'dispatch.shadow.runner'`.

- [ ] **Step 3: Implement `run_one_tick` and rewrite `run_forever` to use it**

Replace the full contents of `src/dispatch/shadow/runner.py` with:

```python
"""Runs the dispatch cycle on a schedule and persists results (Milestone 5).
Shadow mode only: this changes nothing operationally, it just calls
run_dispatch_cycle repeatedly on Settings.cycle_interval_seconds — dispatchers
keep working exactly as before while dispatch_decisions accumulates the
dataset shadow mode exists to produce.

Multi-tenant: iterates all organizations in one process each tick (resolved
open question in the multi-tenancy design spec — per-tenant runner processes
were considered and explicitly deferred as unnecessary complexity for now).
Each tenant's cycle runs in its own session/transaction, and a tenant whose
cycle raises is logged and skipped rather than aborting the whole tick — a
direct consequence of one process now serving every tenant: without this, one
broken tenant would silently stop every other tenant's shadow-mode data from
accumulating too.
"""
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import DispatchRunMode
from dispatch.db.models.tenancy import Organization
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import CycleResult, run_dispatch_cycle


def run_one_tick(
    session_factory,
    route_provider: RouteProvider,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> list[CycleResult]:
    """Runs one dispatch cycle for every organization that currently exists,
    in id order, each in its own session so one tenant's cycle can't see or
    be rolled back by another's. Returns the CycleResult for every tenant
    whose cycle succeeded; a tenant whose cycle raises is logged and
    skipped, not allowed to abort the rest of the tick."""
    with session_factory() as session:
        organization_ids = session.scalars(select(Organization.id).order_by(Organization.id)).all()

    results: list[CycleResult] = []
    for organization_id in organization_ids:
        with session_factory() as session:
            try:
                result = run_dispatch_cycle(
                    session, organization_id, route_provider, now=datetime.now(timezone.utc),
                    horizon_hours=horizon_hours, weights=weights, mode=DispatchRunMode.SHADOW,
                )
            except Exception as exc:  # noqa: BLE001 — one tenant's failure must not stop the others
                print(f"[{datetime.now(timezone.utc).isoformat()}] organization {organization_id} cycle FAILED: {exc}")
                continue
            print(
                f"[{datetime.now(timezone.utc).isoformat()}] org {organization_id} run {result.run_id}: "
                f"{result.n_units} units, {result.n_loads} loads, "
                f"{len(result.assignments)} covered, {result.solver_ms}ms"
            )
            results.append(result)
    return results


def run_forever(
    session_factory,
    route_provider: RouteProvider,
    interval_seconds: int = 60,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> None:
    while True:
        run_one_tick(session_factory, route_provider, horizon_hours=horizon_hours, weights=weights)
        time.sleep(interval_seconds)
```

- [ ] **Step 4: Run to verify the tests pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_runner.py -v`
Expected: PASS (both tests).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/runner.py tests/shadow/test_runner.py
git commit -m "feat: run_forever iterates all organizations per tick, isolating failures per tenant"
```

---

## Task 11: Wire up the demo scripts, run the full suite, and verify against real Postgres

**Files:**
- Modify: `scripts/shadow_replay_demo.py`
- Modify: `scripts/solver_latency_benchmark.py`
- Test: full suite (`pytest -q`), plus a real migration + reseed + demo run against the developer's Supabase database.

**Interfaces:**
- Consumes: `get_or_create_organization` (Task 2), `build_supply`/`build_demand` (Tasks 3–4), `replay_week`/`build_run_metrics`/`import_overrides_csv`/`build_disagreement_report` (Tasks 6–9).
- Produces: nothing new — this task is call-site wiring plus end-to-end verification. `Makefile` needs **no changes**: `seed`/`seed-week` already call `python -m dispatch.seed.generate --days ... --loads-per-day ...` with no `--organization-name`, which now defaults to `"Demo Carrier"` (Task 2) — verify this rather than editing it.

- [ ] **Step 1: Update `scripts/shadow_replay_demo.py` to resolve and thread an organization**

Replace the full contents of `scripts/shadow_replay_demo.py` with:

```python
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

Multi-tenant: resolves (or creates) the "Demo Carrier" organization the seed
script defaults to, and threads organization_id through every call — this
script always operates on one tenant at a time, matching how a real dispatch
operator interacting with one tenant's data would.
"""
import csv
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from dispatch.db.base import SessionLocal
from dispatch.db.models.audit import DispatchDecision
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.seed.generate import DEFAULT_ORGANIZATION_NAME, get_or_create_organization
from dispatch.shadow.metrics import build_run_metrics
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.replay import replay_week
from dispatch.shadow.report import build_disagreement_report

N_SYNTHETIC_OVERRIDES = 5


def make_synthetic_overrides_csv(session, organization_id: int, run_id: int, path: Path) -> int:
    """Picks a few chosen decisions from this run and fabricates a human
    override pointing at a different (also-feasible) unit for the same
    load, if one exists — enough to exercise the report end to end."""
    chosen = (
        session.query(DispatchDecision)
        .filter_by(organization_id=organization_id, run_id=run_id, chosen=True)
        .limit(N_SYNTHETIC_OVERRIDES)
        .all()
    )
    rows = []
    for decision in chosen:
        alternative = (
            session.query(DispatchDecision)
            .filter_by(organization_id=organization_id, run_id=run_id, load_id=decision.load_id, feasible=True)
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
        organization = get_or_create_organization(session, DEFAULT_ORGANIZATION_NAME)
        organization_id = organization.id
        session.commit()

        results = replay_week(session, organization_id, route_provider, start_day=now.date(), cycles_per_day=1)

        print(f"Replayed {len(results)} cycles (1/day for 7 days) for organization {organization_id} ({DEFAULT_ORGANIZATION_NAME!r}).")
        for r in results:
            m = build_run_metrics(session, organization_id, r.run_id)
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
            n = make_synthetic_overrides_csv(session, organization_id, demo_run.run_id, csv_path)
            if n == 0:
                print("\nNo alternative feasible unit existed for any chosen load in this run — "
                      "no synthetic override to demonstrate. Try a larger seed.")
                return
            imported = import_overrides_csv(session, organization_id, str(csv_path), now)
            print(f"\nImported {imported} synthetic dispatcher override(s) for run {demo_run.run_id}.")

            report = build_disagreement_report(session, organization_id, demo_run.run_id)
            print(f"\nDisagreement report for run {demo_run.run_id}:")
            for row in report:
                delta = f"${row.dollar_delta_cents / 100:,.2f}" if row.dollar_delta_cents is not None else "n/a"
                print(
                    f"  load {row.load_id}: solver={row.solver_unit_id} human={row.human_unit_id} "
                    f"delta={delta} reason={row.solver_reason!r}"
                )


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Update `scripts/solver_latency_benchmark.py` to resolve and thread an organization**

In `scripts/solver_latency_benchmark.py`, add the import and update `main()`:

```python
from dispatch.seed.generate import DEFAULT_ORGANIZATION_NAME, get_or_create_organization
```

Replace `main()`'s body with:

```python
def main() -> None:
    now = datetime.now(timezone.utc)
    weights = CostWeights()
    route_provider = CachedRouteProvider(StubRouteProvider())

    with SessionLocal() as session:
        organization = get_or_create_organization(session, DEFAULT_ORGANIZATION_NAME)
        organization_id = organization.id
        session.commit()

        supply_units = build_supply(session, organization_id, now, now + timedelta(hours=HORIZON_HOURS))
        demand_loads = build_demand(session, organization_id, now, now + timedelta(hours=HORIZON_HOURS))

        print(f"supply units: {len(supply_units)}, demand loads: {len(demand_loads)}")
        if len(supply_units) < 100 or len(demand_loads) < 400:
            print("WARNING: seed data doesn't match the 150x500 gate scenario — reseed first.")

        latencies_ms = [run_once(session, supply_units, demand_loads, route_provider, weights, now) for _ in range(N_TRIALS)]

    latencies_ms.sort()
    p50 = statistics.median(latencies_ms)
    p99_index = min(len(latencies_ms) - 1, round(0.99 * (len(latencies_ms) - 1)))
    p99 = latencies_ms[p99_index]

    print(f"trials: {N_TRIALS}")
    print(f"min={latencies_ms[0]}ms  p50={p50}ms  p99={p99}ms  max={latencies_ms[-1]}ms")
    print(f"gate (< 2000ms): {'PASS' if p99 < 2000 else 'FAIL'}")
```

- [ ] **Step 3: Run the full offline test suite**

Run: `.venv/Scripts/pytest.exe -q`
Expected: PASS — all tests (the original 106 plus every test added in Tasks 1–10).

- [ ] **Step 4: Verify the migration against real (Supabase) Postgres**

These commands need the developer's own `.env` with a valid Supabase `DATABASE_URL` (see README.md's Setup section) — they can't be run from this plan in isolation. Run them from a shell with the project venv active:

```bash
alembic downgrade base
alembic upgrade head
python -m dispatch.seed.generate --days 7 --loads-per-day 150
```

Expected: all three succeed with no errors. This is the project's established post-schema-edit workflow (see `HANDOVER.md`) — it also satisfies the spec's "existing seeded data migrated to organization 1 without data loss" requirement: since the project is pre-release with no real customer data, "migration" here means the downgrade/upgrade/reseed cycle recreates the single-tenant demo data under a real `organizations` row (`"Demo Carrier"`, id 1), not a live `ALTER TABLE` backfill.

- [ ] **Step 5: Run the shadow-replay gate demo end to end**

Run: `python scripts/shadow_replay_demo.py`
Expected: prints 7 days of replayed cycles, imports synthetic overrides, and prints a disagreement report — same shape of output as before this plan, now attributed to a real `organizations` row.

- [ ] **Step 6: Commit**

```bash
git add scripts/shadow_replay_demo.py scripts/solver_latency_benchmark.py
git commit -m "feat: thread organization_id through the demo/benchmark scripts"
```

---

## Task 12: Document the scope pivot in `docs/DECISIONS.md`

**Files:**
- Modify: `docs/DECISIONS.md`
- Modify: `README.md`

**Interfaces:** none — documentation only.

- [ ] **Step 1: Add a "Multi-tenancy (scope pivot)" section to `docs/DECISIONS.md`**

Add a new section after the existing `## Database platform: Supabase (2026-08-23)` section (append to the end of the file):

```markdown
## Multi-tenancy: single-tenant internal tool -> multi-tenant SaaS foundation (2026-08-23)

The user clarified the actual goal for this project: a SaaS product sold to
multiple trucking companies, not an internal tool for one carrier. This is a
real scope pivot from the build prompt's original framing (`docs/dispatch-architecture-v2.md`
scoped a single-tenant system), not a continuation of it. Full design in
`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`; summary of what
was decided and built:

- **Isolation model: shared tables + `organization_id` column**, not
  schema-per-tenant or database-per-tenant — the standard, cheapest-to-operate
  approach for early-stage B2B SaaS, chosen explicitly since there's no known
  compliance requirement forcing heavier isolation yet.
- **Every tenant-owned table** (drivers, tractors, trailers, power_units,
  facilities, loads, stops, load_requirements, assignments, assignment_stops,
  dispatch_runs, dispatch_decisions, dispatcher_overrides,
  facility_dwell_stats, positions, hos_clocks) got a required
  `organization_id` FK, indexed. `hos_clocks` carries it directly
  (denormalized from `drivers.organization_id`) since `solver/supply.py`
  queries it heavily. `market_values` is the one table that stays global —
  KMA-based market pricing is industry data, not carrier-specific.
- **Previously globally-unique columns became unique per tenant**:
  `drivers.cdl_number`, `tractors.unit_number`, `trailers.unit_number`,
  `loads.reference_number`. Two organizations seeded with the same
  deterministic `rng_seed` now produce identical CDL/unit numbers without
  colliding — exercised directly in `tests/seed/test_generate.py`.
- **No ambient/thread-local "current tenant."** Every DB-touching function
  gained an explicit `organization_id: int` parameter, always the second
  positional argument right after `session` — matches how this codebase
  already threads `now`, `weights`, and `route_provider` explicitly, and is a
  deliberate defense against the exact class of bug (a forgotten ambient
  context) that causes cross-tenant data leaks.
- **Migration `0001` was edited in place**, not stacked, consistent with
  every prior schema change in this project (still pre-release, no real data
  to preserve). It declares `organization_id NOT NULL` directly on every
  `create_table` call rather than backfilling nullable columns, since the
  established post-edit workflow (`alembic downgrade base && alembic upgrade
  head`, then reseed) never runs against live data anyway.
- **Two open questions from the spec were resolved before implementation**
  (asked of the user directly, not guessed):
  - `run_forever` iterates all organizations in one process, sequentially,
    one dispatch cycle per tenant per tick — `shadow/runner.py`'s
    `run_one_tick`. Per-tenant runner processes were considered and
    explicitly deferred. A tenant whose cycle raises is logged and skipped,
    not allowed to abort the rest of the tick.
  - `CostWeights` stays global, not per-tenant, for now — YAGNI until a
    second real tenant needs different weights.
- **Cross-tenant-leak tests exist for every DB-touching function that changed**
  (`build_supply`, `build_demand`, `run_dispatch_cycle`, `replay_day`,
  `build_disagreement_report`, the shadow metrics functions, `run_one_tick`),
  each proving one organization's query never returns another's rows — not
  just that the new column round-trips.
- **Known accepted simplification, not a defect**: `facilities` (and
  therefore `facility_dwell_stats`) are tenant-scoped, so two carriers
  serving the same physical shipper each get their own `facilities` row —
  no cross-tenant facility/dwell-stats sharing even though the underlying
  physical dwell time is genuinely shared. Revisit if dwell-stats accuracy
  across tenants ever matters.
- **Explicitly out of scope for this sub-project** (each needs its own
  brainstorming pass later, per the spec): dispatcher-facing UI,
  accounts/auth, customer self-service onboarding, billing, signup/marketing.
```

- [ ] **Step 2: Add the new `tenancy` model module to README's project layout list**

In `README.md`'s `## Project layout` section, update the `db/models/` line from:

```
    models/            one module per domain area (assets, hos, loads, assignments, audit, reference, telemetry)
```

to:

```
    models/            one module per domain area (tenancy, assets, hos, loads, assignments, audit, reference, telemetry)
```

- [ ] **Step 3: Commit**

```bash
git add docs/DECISIONS.md README.md
git commit -m "docs: record the multi-tenancy scope pivot in DECISIONS.md"
```

---

## Self-Review

**Spec coverage** — every section of `docs/superpowers/specs/2026-08-23-multi-tenancy-design.md` maps to a task:
- Isolation model, `organizations` table, every tenant table + `hos_clocks` denormalization, `market_values` staying global, composite uniqueness, "edit `0001` in place" migration approach, existing-data handling -> **Task 1** (schema/models) + **Task 11 Step 4** (real-Postgres verification).
- Service-layer changes: `seed/generate.py` -> **Task 2**; `solver/supply.py` -> **Task 3**; `solver/demand.py` -> **Task 4**; `solver/cycle.py` -> **Task 5**; `shadow/overrides.py` -> **Task 6**; `shadow/report.py` -> **Task 7**; `shadow/metrics.py` -> **Task 8**; `shadow/replay.py` -> **Task 9**; `shadow/runner.py` -> **Task 10**.
- No ambient tenant context -> enforced throughout via the `organization_id`-as-second-positional-parameter convention (Global Constraints + every task).
- `dispatch/cost/*`, `dispatch/hos/*`, `dispatch/routing/*` need no changes -> explicitly not touched by any task; stated in Global Constraints.
- Testing strategy's 5 numbered items -> composite-uniqueness cross-tenant test (**Task 1**, also **Task 2**'s seed-collision test), `build_supply`/`build_demand` cross-tenant-leak tests (**Tasks 3–4**), `run_dispatch_cycle` cross-tenant test (**Task 5**), full suite re-run with `organization_id` threaded through every fixture (**Task 11 Step 3**).
- Open questions -> both resolved with the user before this plan was written (runner architecture: one process/all tenants, **Task 10**; `CostWeights`: stays global, untouched by any task) and recorded in the spec itself and in **Task 12**.
- Facility dedup across tenants -> accepted simplification, explicitly out of scope, documented in **Task 12** rather than built.
- Definition of done -> migration up/down (**Task 11 Step 4**), existing data migrated to org 1 (**Task 11 Step 4**'s note), every listed function takes `organization_id` (**Tasks 2–10**), cross-tenant-leak tests exist and pass (**Tasks 1, 3, 4, 5, 6/7, 8, 9, 10**), full suite passes (**Task 11 Step 3**), `docs/DECISIONS.md` updated (**Task 12**).

**Placeholder scan** — no `TBD`/`TODO`/"add appropriate handling" in any step; every code block is complete, runnable file content, not a diff fragment or a "similar to Task N" reference.

**Type/signature consistency** — `organization_id: int` is the second positional parameter everywhere it appears: `build_supply`, `build_demand`, `run_dispatch_cycle`, `import_overrides_csv`, `build_disagreement_report`, `replay_day`, `replay_week`, and all five `shadow/metrics.py` functions. `CycleResult`, `DisagreementRow`, and `RunMetrics` are unchanged dataclasses reused verbatim across every task that touches their producers/consumers. `make_organization`/`org_id` fixtures (Task 1) are the only test helpers introduced, and every later task's tests consume them by name with no redefinition.

