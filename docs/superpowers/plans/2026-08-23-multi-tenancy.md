# Multi-tenancy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every tenant-owned table carry an `organization_id`, thread an explicit `organization_id: int` parameter through every DB-touching function, and prove cross-tenant isolation with direct leak tests — so multiple carriers' data can coexist in one database with no possibility of one tenant's queries returning another's rows.

**Architecture:** Shared tables + `organization_id` column (not schema/DB-per-tenant). No ambient/thread-local tenant context — `organization_id` is threaded explicitly through every function signature, the same way `now`/`weights`/`route_provider` already are. `market_values` stays global. `CostWeights` stays global (not per-tenant, per explicit decision below).

**Tech Stack:** Python 3.12, SQLAlchemy 2.0 (declarative `Mapped`/`mapped_column`), Alembic, pytest, SQLite-backed `sqlite_session` fixture for tests, Postgres for real migrations.

**Spec:** `docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`

## Global Constraints

- Every tenant-owned table gets `organization_id BIGINT NOT NULL REFERENCES organizations(id)` — the exact table list is: `drivers`, `tractors`, `trailers`, `power_units`, `facilities`, `loads`, `stops`, `load_requirements`, `assignments`, `assignment_stops`, `dispatch_runs`, `dispatch_decisions`, `dispatcher_overrides`, `facility_dwell_stats`, `positions`, `hos_clocks`. `market_values` stays global — no `organization_id`.
- Composite uniqueness replaces global uniqueness: `drivers.cdl_number`, `tractors.unit_number`, `trailers.unit_number`, `loads.reference_number` all become `UNIQUE(organization_id, <column>)`.
- Every DB-touching function gains an explicit `organization_id: int` parameter placed immediately after `session` (or after `session_factory` for `run_forever`). No ambient/thread-local tenant context, ever.
- `dispatch/cost/*`, `dispatch/hos/*`, `dispatch/routing/*`, `dispatch/solver/feasibility.py`, `dispatch/solver/matching.py`, `dispatch/solver/parallel.py`, `dispatch/solver/types.py` need **no changes** — they're pure and DB-free.
- Schema changes are made by editing `alembic/versions/0001_initial_schema.py` in place (this project's established pre-release convention — see `docs/DECISIONS.md`), not by stacking a new migration.
- Resolved open questions (do not re-litigate): `run_forever` loops over all tenants within **one process** (not one process per tenant). `CostWeights` stays **global** for all tenants (not per-tenant) — no code changes needed for this item, it's a non-decision.
- Every existing test that constructs a model row must pass an explicit `organization_id` — SQLite's `create_all` will enforce `NOT NULL` just like Postgres does.

---

## Task 1: Organization model, `organization_id` on every tenant table, composite uniqueness, migration

**Files:**
- Create: `src/dispatch/db/models/organization.py`
- Modify: `src/dispatch/db/models/__init__.py`
- Modify: `src/dispatch/db/models/assets.py`
- Modify: `src/dispatch/db/models/loads.py`
- Modify: `src/dispatch/db/models/assignments.py`
- Modify: `src/dispatch/db/models/audit.py`
- Modify: `src/dispatch/db/models/hos.py`
- Modify: `src/dispatch/db/models/reference.py`
- Modify: `src/dispatch/db/models/telemetry.py`
- Modify: `alembic/versions/0001_initial_schema.py`
- Modify: `tests/test_models_roundtrip.py`
- Test: `tests/test_multi_tenancy_schema.py` (new)

**Interfaces:**
- Produces: `Organization(id, name, created_at)` in `dispatch.db.models.organization`, importable as `from dispatch.db.models.organization import Organization`. Every tenant-owned model gains `organization_id: Mapped[int]` (FK to `organizations.id`). This is the foundation every later task's `organization_id: int` parameters get their values validated against.

**Note on the spec's "backfill existing data" instruction:** the spec (Migration approach section) describes inserting one `organizations` row and backfilling `organization_id` onto every existing row before adding the `NOT NULL` constraint — that phrasing assumes migrating a live, already-populated database. This project's established convention (also restated in the spec) is different: pre-release schema changes edit migration `0001` in place and get applied via `alembic downgrade base && alembic upgrade head` against an empty database, then reseeded (see `HANDOVER.md`'s Environment section and every prior milestone's schema change in `docs/DECISIONS.md`). Since `0001` is edited to declare `organization_id` `NOT NULL` from table creation, there is no existing-row backfill to write — the "existing single-tenant data becomes organization 1" requirement is satisfied instead by `seed/generate.py` defaulting to an organization named "Demo Carrier" (Task 2), which is organization id 1 on a fresh database. This is a deliberate, spec-sanctioned deviation (the spec itself says a new migration — and by extension this reasoning — is "not wrong, just a deviation... worth noting if taken"), not an oversight.

- [ ] **Step 1: Write the failing cross-tenant uniqueness test**

Create `tests/test_multi_tenancy_schema.py`:

```python
"""Multi-tenancy schema: proves the composite uniqueness constraints work —
two organizations can each have a driver/tractor/trailer/load with the same
business-facing identifier without a uniqueness violation (Testing Strategy
item 1 in docs/superpowers/specs/2026-08-23-multi-tenancy-design.md)."""
from datetime import datetime, timezone

from dispatch.db.models.assets import Driver, Tractor, Trailer
from dispatch.db.models.enums import DriverPayType, EquipmentType, LoadStatus
from dispatch.db.models.loads import Load
from dispatch.db.models.organization import Organization

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_org(session, name):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def test_two_organizations_can_each_have_a_driver_with_the_same_cdl_number(sqlite_session):
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")

    sqlite_session.add(Driver(organization_id=org_a.id, cdl_number="CDL-SHARED", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[]))
    sqlite_session.add(Driver(organization_id=org_b.id, cdl_number="CDL-SHARED", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[]))
    sqlite_session.commit()  # must not raise IntegrityError

    drivers = sqlite_session.query(Driver).filter_by(cdl_number="CDL-SHARED").all()
    assert len(drivers) == 2
    assert {d.organization_id for d in drivers} == {org_a.id, org_b.id}


def test_two_organizations_can_each_have_a_tractor_with_the_same_unit_number(sqlite_session):
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")

    sqlite_session.add(Tractor(organization_id=org_a.id, unit_number="T-1", cost_per_mile_cents=65))
    sqlite_session.add(Tractor(organization_id=org_b.id, unit_number="T-1", cost_per_mile_cents=65))
    sqlite_session.commit()

    assert sqlite_session.query(Tractor).filter_by(unit_number="T-1").count() == 2


def test_two_organizations_can_each_have_a_trailer_with_the_same_unit_number(sqlite_session):
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")

    sqlite_session.add(Trailer(organization_id=org_a.id, unit_number="R-1", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000))
    sqlite_session.add(Trailer(organization_id=org_b.id, unit_number="R-1", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000))
    sqlite_session.commit()

    assert sqlite_session.query(Trailer).filter_by(unit_number="R-1").count() == 2


def test_two_organizations_can_each_have_a_load_with_the_same_reference_number(sqlite_session):
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")

    sqlite_session.add(Load(organization_id=org_a.id, reference_number="L-SHARED", status=LoadStatus.NEW, revenue_cents=100000, created_at=NOW))
    sqlite_session.add(Load(organization_id=org_b.id, reference_number="L-SHARED", status=LoadStatus.NEW, revenue_cents=100000, created_at=NOW))
    sqlite_session.commit()

    assert sqlite_session.query(Load).filter_by(reference_number="L-SHARED").count() == 2
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/test_multi_tenancy_schema.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'dispatch.db.models.organization'` (or `ImportError`, since `Organization` doesn't exist yet, and `Driver`/`Tractor`/`Trailer`/`Load` don't accept `organization_id` yet).

- [ ] **Step 3: Create the Organization model**

Create `src/dispatch/db/models/organization.py`:

```python
"""The tenant. Every other domain table (except market_values, which is
global industry data) is scoped to one organization via organization_id."""
from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    created_at: Mapped[datetime]
```

- [ ] **Step 4: Register it in the models package**

Edit `src/dispatch/db/models/__init__.py` — full new content:

```python
"""Import every model module so Base.metadata is fully populated for Alembic
autogenerate and for create_all() in tests."""
from dispatch.db.models.organization import Organization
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

- [ ] **Step 5: Add `organization_id` + composite uniqueness to `assets.py`**

Replace the full content of `src/dispatch/db/models/assets.py`:

```python
"""Drivers, tractors, trailers, and power units are deliberately separate tables
(architecture §3): equipment type lives on the trailer, endorsements on the
driver, and a power unit is the tuple that actually supplies capacity.

`Facility` is not in the architecture doc's §8 schema, but `stops.facility_id`
and `facility_dwell_stats.facility_id` both reference it, so it must exist for
referential integrity. Recorded in DECISIONS.md as an addition.

Every table here is tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md. cdl_number and the
two unit_number columns were globally unique pre-multi-tenancy; they are now
UNIQUE(organization_id, <column>) since a second tenant seeding the same
business-facing identifier is expected, not an error.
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    unit_number: Mapped[str]
    eld_device_id: Mapped[str | None]
    vin: Mapped[str | None]
    cost_per_mile_cents: Mapped[int]
    status: Mapped[AssetStatus] = mapped_column(SAEnum(AssetStatus, native_enum=False), default=AssetStatus.ACTIVE)


class Trailer(Base):
    __tablename__ = "trailers"
    __table_args__ = (UniqueConstraint("organization_id", "unit_number", name="uq_trailers_org_unit_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    name: Mapped[str]
    lat: Mapped[float]
    lon: Mapped[float]
```

- [ ] **Step 6: Add `organization_id` + composite uniqueness to `loads.py`**

Replace the full content of `src/dispatch/db/models/loads.py`:

```python
"""Loads are stop sequences, not origin/destination pairs (architecture §3).
A two-stop load is just the common case, not a special-cased shape.

Tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md. reference_number
was globally unique pre-multi-tenancy; it's now UNIQUE(organization_id,
reference_number). stops' existing UNIQUE(load_id, sequence) needs no change
— a load already implies a tenant transitively.
"""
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    equipment_type: Mapped[EquipmentType] = mapped_column(SAEnum(EquipmentType, native_enum=False))
    min_length_ft: Mapped[int]
    max_weight_lb: Mapped[int]
    required_endorsements: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    temp_f: Mapped[int | None]
    team_required: Mapped[bool] = mapped_column(default=False)
```

- [ ] **Step 7: Add `organization_id` to `assignments.py`**

Replace the full content of `src/dispatch/db/models/assignments.py`:

```python
"""Plan stability (§6.3) and holds (§7) are out of scope for the MVP — nothing
is committed in shadow mode, so nothing can churn. The `state` enum and the
distinction from `dispatch_decisions` (every considered pair) vs. `assignments`
(a committed plan) are kept so V1/V2 can add commitment without a schema change.
TODO(v1): plan-stability switching penalty, see architecture §6.3.
TODO(v1): TTL holds + reaper + idempotency keys, see architecture §7.

Tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md.
"""
from datetime import datetime

from sqlalchemy import ForeignKey, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import AssignmentState


class Assignment(Base):
    __tablename__ = "assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    planned_arrival: Mapped[datetime]
    planned_departure: Mapped[datetime]
    actual_arrival: Mapped[datetime | None]
    actual_departure: Mapped[datetime | None]
```

- [ ] **Step 8: Add `organization_id` to `audit.py`**

Replace the full content of `src/dispatch/db/models/audit.py`:

```python
"""dispatch_decisions is the product's memory: one row per (truck, load) pair
the solver considered, feasible or not, chosen or not, with the full cost
breakdown (invariant 4). This is not debug logging — it is the entire dataset
shadow mode and the disagreement report (Milestone 5) are built from.

Tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md.
"""
from datetime import datetime

from sqlalchemy import ForeignKey, Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason


class DispatchRun(Base):
    __tablename__ = "dispatch_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    run_id: Mapped[int] = mapped_column(ForeignKey("dispatch_runs.id"))
    load_id: Mapped[int] = mapped_column(ForeignKey("loads.id"))
    solver_unit_id: Mapped[int | None] = mapped_column(ForeignKey("power_units.id"))
    human_unit_id: Mapped[int | None] = mapped_column(ForeignKey("power_units.id"))
    reason_code: Mapped[str | None]
    notes: Mapped[str | None]
    created_at: Mapped[datetime]
```

- [ ] **Step 9: Add `organization_id` to `hos.py`**

Replace the full content of `src/dispatch/db/models/hos.py`:

```python
"""HOS clock cache. Architecture §4.3: the ELD is the source of truth for duty
status, not this table — this is a cache and must be treated as one. `as_of`
is what lets the pipeline degrade to advisory mode when sync lags (Milestone 5+;
the MVP's EldProvider is a stub, see dispatch/hos/eld.py).

Tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md — kept as its own
column rather than requiring a join through drivers, since hos_clocks is
queried directly and heavily in solver/supply.py.
"""
from datetime import datetime

from sqlalchemy import Enum as SAEnum, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base
from dispatch.db.models.enums import DutyStatus, SleeperSplitState


class HosClock(Base):
    __tablename__ = "hos_clocks"

    driver_id: Mapped[int] = mapped_column(ForeignKey("drivers.id"), primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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

- [ ] **Step 10: Add `organization_id` to `reference.py` (FacilityDwellStats only)**

Replace the full content of `src/dispatch/db/models/reference.py`:

```python
"""Static/slow-moving reference data feeding the Milestone 3 cost model.
facility_dwell_stats starts empty and fills from real ELD arrival/departure
data; market_values starts as a hand-set index per architecture §5.

facility_dwell_stats is tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md. market_values
stays global — KMA-based market pricing is industry data, not carrier-specific.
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
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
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

- [ ] **Step 11: Add `organization_id` to `telemetry.py`**

Replace the full content of `src/dispatch/db/models/telemetry.py`:

```python
"""GPS history, out of the transactional path (architecture §8). Partitioning by
recorded_at range is a real production concern but not required at MVP scale —
deferred per the anti-goal against over-engineering infrastructure ahead of the
decision logic. TODO(scale): convert to a partitioned table when position volume
warrants it.

Tenant-scoped (organization_id) per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md.
"""
from datetime import datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from dispatch.db.base import Base


class Position(Base):
    __tablename__ = "positions"

    tractor_id: Mapped[int] = mapped_column(ForeignKey("tractors.id"), primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    lat: Mapped[float]
    lon: Mapped[float]
    speed_mph: Mapped[float]
    heading: Mapped[float]
    odometer: Mapped[int]
```

- [ ] **Step 12: Update the migration**

Replace the full content of `alembic/versions/0001_initial_schema.py`:

```python
"""initial schema — Milestone 0 domain model (architecture §8), extended
in place for multi-tenancy per
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md (this project is
pre-release, so schema evolution edits this migration in place rather than
stacking a new one — see docs/DECISIONS.md).

Revision ID: 0001
Revises:
Create Date: 2026-08-22

Hand-written rather than autogenerated: the initial schema should be reviewable
in one pass, and autogenerate needs a live DB to diff against, which this
project does not require just to define its starting point.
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
    )

    op.create_table(
        "drivers",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("tractor_id", sa.Integer, sa.ForeignKey("tractors.id"), nullable=False),
        sa.Column("trailer_id", sa.Integer, sa.ForeignKey("trailers.id"), nullable=True),
        sa.Column("driver_ids", postgresql.ARRAY(sa.BigInteger), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "hos_clocks",
        sa.Column("driver_id", sa.Integer, sa.ForeignKey("drivers.id"), primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("planned_arrival", sa.DateTime(timezone=True), nullable=False),
        sa.Column("planned_departure", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actual_arrival", sa.DateTime(timezone=True), nullable=True),
        sa.Column("actual_departure", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "dispatch_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False),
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

- [ ] **Step 13: Update `tests/test_models_roundtrip.py` to pass `organization_id` everywhere**

This file only proves model round-trip shape (Milestone 0's gate), not multi-tenancy — that's `test_multi_tenancy_schema.py`'s job — so a single fixed `organization_id=1` on every constructor call is correct here. Replace the full content of `tests/test_models_roundtrip.py`:

```python
"""Milestone 0 gate: every table in the domain model can be written and read
back with the right shape. Not a business-logic test — HOS, cost, and solver
correctness are Milestones 1, 3, and 4.

Every constructor call passes organization_id=1 (Task 1 of
docs/superpowers/plans/2026-08-23-multi-tenancy.md made the column
NOT NULL) — this file proves round-trip shape, not tenant isolation, so a
single fixed tenant id is correct here. MarketValue is the one exception:
it stays global, no organization_id.
"""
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


def test_asset_split_round_trip(sqlite_session):
    """Driver, tractor, trailer are separate rows; a power unit ties them
    together with an array of driver ids so team ops are expressible."""
    driver1 = Driver(
        organization_id=1,
        cdl_number="CDL-1", domicile_lat=44.98, domicile_lon=-93.27,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=["HAZMAT"],
    )
    driver2 = Driver(
        organization_id=1,
        cdl_number="CDL-2", domicile_lat=44.98, domicile_lon=-93.27,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=58, endorsements=[],
    )
    tractor = Tractor(organization_id=1, unit_number="T-1", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=1, unit_number="R-1", equipment_type=EquipmentType.REEFER, length_ft=53, max_weight_lb=44000)
    sqlite_session.add_all([driver1, driver2, tractor, trailer])
    sqlite_session.flush()

    team_unit = PowerUnit(
        organization_id=1,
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


def test_load_is_a_stop_sequence_not_a_pair(sqlite_session):
    """A load with 2 pickups + 1 delivery must round-trip as three ordered
    stops, not collapse to origin/destination."""
    facility_a = Facility(organization_id=1, name="A", lat=41.0, lon=-91.0)
    facility_b = Facility(organization_id=1, name="B", lat=42.0, lon=-90.0)
    facility_c = Facility(organization_id=1, name="C", lat=43.0, lon=-89.0)
    sqlite_session.add_all([facility_a, facility_b, facility_c])
    sqlite_session.flush()

    load = Load(
        organization_id=1,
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
            load_id=load.id, organization_id=1, equipment_type=EquipmentType.DRY_VAN,
            min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False,
        )
    )
    now = datetime.now(timezone.utc)
    for seq, (stop_type, facility) in enumerate(
        [(StopType.PICKUP, facility_a), (StopType.PICKUP, facility_b), (StopType.DELIVERY, facility_c)], start=1
    ):
        sqlite_session.add(
            Stop(
                organization_id=1, load_id=load.id, sequence=seq, stop_type=stop_type, facility_id=facility.id,
                lat=facility.lat, lon=facility.lon, appointment_type=AppointmentType.WINDOW,
                window_start=now, window_end=now, service_time_minutes=45, weight_lb=20000, driver_load=False,
            )
        )
    sqlite_session.commit()

    stops = sqlite_session.query(Stop).filter_by(load_id=load.id).order_by(Stop.sequence).all()
    assert [s.stop_type for s in stops] == [StopType.PICKUP, StopType.PICKUP, StopType.DELIVERY]
    req = sqlite_session.get(LoadRequirement, load.id)
    assert req.equipment_type == EquipmentType.DRY_VAN


def test_hos_clock_round_trip(sqlite_session):
    driver = Driver(
        organization_id=1,
        cdl_number="CDL-3", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.HOURLY, pay_rate_cents=2500, endorsements=[],
    )
    sqlite_session.add(driver)
    sqlite_session.flush()

    sqlite_session.add(
        HosClock(
            organization_id=1,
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


def test_dispatch_decision_logs_infeasible_and_feasible_pairs(sqlite_session):
    """Invariant 4: every considered pair is logged, feasible or not, with a
    cost breakdown — this is the shadow-mode dataset, not debug logging."""
    tractor = Tractor(organization_id=1, unit_number="T-9", cost_per_mile_cents=60)
    trailer = Trailer(organization_id=1, unit_number="R-9", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000)
    driver = Driver(
        organization_id=1,
        cdl_number="CDL-9", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[],
    )
    sqlite_session.add_all([tractor, trailer, driver])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=1, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=datetime.now(timezone.utc))
    load = Load(organization_id=1, reference_number="L-TEST-0002", status=LoadStatus.NEW, revenue_cents=100000, purchased_transport_cost_cents=115000, created_at=datetime.now(timezone.utc))
    sqlite_session.add_all([unit, load])
    sqlite_session.flush()

    run = DispatchRun(
        organization_id=1,
        ran_at=datetime.now(timezone.utc), horizon_end=datetime.now(timezone.utc),
        n_units=1, n_loads=1, solver_ms=5, total_cost_cents=41200, mode=DispatchRunMode.SHADOW,
    )
    sqlite_session.add(run)
    sqlite_session.flush()

    breakdown = {"deadhead_cost_cents": 4800, "driver_pay_cents": 36400}
    assert sum(breakdown.values()) == 41200  # invariant 5: breakdown sums exactly to total

    sqlite_session.add(
        DispatchDecision(
            organization_id=1, run_id=run.id, load_id=load.id, power_unit_id=unit.id,
            feasible=True, infeasibility_reason=None, cost_cents=41200,
            cost_breakdown=breakdown, chosen=True,
        )
    )
    sqlite_session.add(
        DispatcherOverride(
            organization_id=1, run_id=run.id, load_id=load.id, solver_unit_id=unit.id, human_unit_id=None,
            reason_code="CUSTOMER_PREFERENCE", notes="test", created_at=datetime.now(timezone.utc),
        )
    )
    sqlite_session.commit()

    decision = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).one()
    assert decision.chosen is True
    assert decision.cost_breakdown == breakdown


def test_assignment_state_defaults_tentative_and_stays_uncommitted(sqlite_session):
    """MVP is read-only w.r.t. operations (invariant 7): assignments produced
    in shadow mode default to TENTATIVE and are never auto-committed."""
    tractor = Tractor(organization_id=1, unit_number="T-5", cost_per_mile_cents=60)
    driver = Driver(organization_id=1, cdl_number="CDL-5", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, endorsements=[])
    sqlite_session.add_all([tractor, driver])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=1, tractor_id=tractor.id, driver_ids=[driver.id], effective_from=datetime.now(timezone.utc))
    load = Load(organization_id=1, reference_number="L-TEST-0003", status=LoadStatus.NEW, revenue_cents=100000, created_at=datetime.now(timezone.utc))
    sqlite_session.add_all([unit, load])
    sqlite_session.flush()

    assignment = Assignment(
        organization_id=1, load_id=load.id, power_unit_id=unit.id, planned_cost_cents=50000,
        created_by="SOLVER", created_at=datetime.now(timezone.utc),
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()

    fetched = sqlite_session.get(Assignment, assignment.id)
    assert fetched.state == AssignmentState.TENTATIVE
    assert fetched.committed_at is None


def test_reference_and_telemetry_tables_round_trip(sqlite_session):
    facility = Facility(organization_id=1, name="Test Yard", lat=41.5, lon=-90.5)
    sqlite_session.add(facility)
    sqlite_session.flush()

    tractor = Tractor(organization_id=1, unit_number="T-7", cost_per_mile_cents=60)
    sqlite_session.add(tractor)
    sqlite_session.flush()

    sqlite_session.add(FacilityDwellStats(facility_id=facility.id, day_of_week=2, hour_bucket=14, organization_id=1, p50_minutes=90, p90_minutes=180, sample_size=12))
    sqlite_session.add(MarketValue(kma_code="MSP", as_of_date=date.today(), value_index=105, source="hand_set_seed_v1"))
    sqlite_session.add(Position(tractor_id=tractor.id, recorded_at=datetime.now(timezone.utc), organization_id=1, lat=41.5, lon=-90.5, speed_mph=62.0, heading=180.0, odometer=123456))
    sqlite_session.commit()

    assert sqlite_session.query(FacilityDwellStats).count() == 1
    assert sqlite_session.query(MarketValue).count() == 1
    assert sqlite_session.query(Position).count() == 1
```

- [ ] **Step 14: Run the full test suite to confirm everything in Task 1's scope passes**

Run: `.venv/Scripts/pytest.exe tests/test_multi_tenancy_schema.py tests/test_models_roundtrip.py -v`
Expected: All PASS.

- [ ] **Step 15: Commit**

```bash
git add src/dispatch/db/models/organization.py src/dispatch/db/models/__init__.py src/dispatch/db/models/assets.py src/dispatch/db/models/loads.py src/dispatch/db/models/assignments.py src/dispatch/db/models/audit.py src/dispatch/db/models/hos.py src/dispatch/db/models/reference.py src/dispatch/db/models/telemetry.py alembic/versions/0001_initial_schema.py tests/test_models_roundtrip.py tests/test_multi_tenancy_schema.py
git commit -m "feat: add organization_id to every tenant-owned table"
```

---

## Task 2: `seed/generate.py` — thread `organization_id` through seeding

**Files:**
- Modify: `src/dispatch/seed/generate.py`
- Test: `tests/seed/__init__.py` (new, empty)
- Test: `tests/seed/test_generate.py` (new)

**Interfaces:**
- Consumes: `Organization` from `dispatch.db.models.organization` (Task 1).
- Produces: `get_or_create_organization(session: Session, name: str) -> Organization`. `seed_facilities(session, organization_id, rng) -> list[Facility]`. `seed_fleet(session, organization_id, rng, now, n_power_units=N_POWER_UNITS) -> list[PowerUnit]`. `seed_loads_for_day(session, organization_id, rng, facilities, day, n_loads, start_ref_idx) -> None`. `run(days=1, loads_per_day=150, rng_seed=42, n_power_units=60, organization_name="Demo Carrier", organization_id=None) -> None`. These are consumed directly by Task 9's script updates and are the standard way any future test/script seeds tenant-scoped data.

- [ ] **Step 1: Write the failing test**

Create `tests/seed/__init__.py` (empty file), then create `tests/seed/test_generate.py`:

```python
"""Multi-tenant seeding: two calls to run()/seed_fleet() with different
organizations must not leak rows across tenants, and get_or_create_organization
must not create a duplicate on a second call with the same name."""
from datetime import datetime, timezone

import random

from dispatch.db.models.assets import Driver, PowerUnit
from dispatch.db.models.organization import Organization
from dispatch.seed.generate import get_or_create_organization, seed_facilities, seed_fleet

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_get_or_create_organization_creates_once_then_reuses(sqlite_session):
    org1 = get_or_create_organization(sqlite_session, "Demo Carrier")
    sqlite_session.commit()
    org2 = get_or_create_organization(sqlite_session, "Demo Carrier")

    assert org1.id == org2.id
    assert sqlite_session.query(Organization).count() == 1


def test_seed_fleet_scopes_every_row_to_the_given_organization(sqlite_session):
    org_a = get_or_create_organization(sqlite_session, "Carrier A")
    org_b = get_or_create_organization(sqlite_session, "Carrier B")
    sqlite_session.commit()
    rng = random.Random(1)

    seed_fleet(sqlite_session, org_a.id, rng, NOW, n_power_units=3)
    sqlite_session.commit()
    seed_fleet(sqlite_session, org_b.id, rng, NOW, n_power_units=2)
    sqlite_session.commit()

    units_a = sqlite_session.query(PowerUnit).filter_by(organization_id=org_a.id).all()
    units_b = sqlite_session.query(PowerUnit).filter_by(organization_id=org_b.id).all()
    assert len(units_a) == 3
    assert len(units_b) == 2
    assert sqlite_session.query(Driver).filter_by(organization_id=org_a.id).count() == 4  # +1 for the team's second driver
    assert sqlite_session.query(Driver).filter_by(organization_id=org_b.id).count() == 3
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/seed/test_generate.py -v`
Expected: FAIL — `ImportError: cannot import name 'get_or_create_organization'`.

- [ ] **Step 3: Update `seed/generate.py`**

Replace the full content of `src/dispatch/seed/generate.py`:

```python
"""Synthetic fleet + load generator (architecture-doc Milestone 0 requirement):
60 power units across a Midwest footprint, mixed dry van and reefer, a few
hazmat-endorsed drivers, one team, and ~150 loads/day with a realistic mix of
strict appointments, windows, FCFS, and multi-stop loads.

Fully deterministic: every random draw comes from a single seeded
random.Random instance, never the global `random` module, so the same
(rng_seed, days) always produces byte-identical rows (invariant 8's spirit
applied to test data, not just the solver).

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
every seeded row is scoped to one organization_id, resolved once per run()
call via get_or_create_organization (default "Demo Carrier" — this is what
becomes organization 1 on a fresh database, keeping the existing single-tenant
seeded data working as tenant 1).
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
from dispatch.db.models.organization import Organization
from dispatch.db.models.reference import MarketValue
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
    org = session.scalars(select(Organization).where(Organization.name == name)).first()
    if org is not None:
        return org
    org = Organization(name=name, created_at=datetime.now(timezone.utc))
    session.add(org)
    session.flush()
    return org


def seed_facilities(session: Session, organization_id: int, rng: random.Random) -> list[Facility]:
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
        # Global, not tenant-scoped: KMA market pricing is industry data.
        session.add(
            MarketValue(
                kma_code=kma,
                as_of_date=as_of,
                value_index=rng.randint(80, 130),  # 100 = neutral; >100 = tight/hot market
                source="hand_set_seed_v1",
            )
        )


def seed_fleet(
    session: Session, organization_id: int, rng: random.Random, now: datetime, n_power_units: int = N_POWER_UNITS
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
    session: Session,
    organization_id: int,
    rng: random.Random,
    facilities: list[Facility],
    day: date,
    n_loads: int,
    start_ref_idx: int,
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
                load_id=load.id,
                organization_id=organization_id,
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
    organization_id: int | None = None,
) -> None:
    rng = random.Random(rng_seed)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    today = now.date()

    Base.metadata.create_all(bind=engine, checkfirst=True)

    with SessionLocal() as session:
        if organization_id is not None:
            org = session.get(Organization, organization_id)
            if org is None:
                raise ValueError(f"No organization with id={organization_id} exists — seed it via --organization-name first")
        else:
            org = get_or_create_organization(session, organization_name)
            session.commit()

        facilities = seed_facilities(session, org.id, rng)
        seed_market_values(session, rng, today)
        seed_fleet(session, org.id, rng, now, n_power_units=n_power_units)

        for day_idx in range(days):
            day = today - timedelta(days=(days - 1 - day_idx))
            seed_loads_for_day(session, org.id, rng, facilities, day, loads_per_day, start_ref_idx=day_idx * loads_per_day)

        session.commit()

    print(f"Seeded organization {org.id} ({org.name}): {n_power_units} power units, {days} day(s) x {loads_per_day} loads (rng_seed={rng_seed}).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=1, help="Number of days of loads to seed (Milestone 5 replay uses 7)")
    parser.add_argument("--loads-per-day", type=int, default=LOADS_PER_DAY_DEFAULT)
    parser.add_argument("--rng-seed", type=int, default=42)
    parser.add_argument("--power-units", type=int, default=N_POWER_UNITS, help="Fleet size (Milestone 4's latency gate uses 150)")
    parser.add_argument("--organization-name", type=str, default=DEFAULT_ORGANIZATION_NAME, help="Get-or-create an organization by name (default: 'Demo Carrier', which becomes organization 1 on a fresh database)")
    parser.add_argument("--organization-id", type=int, default=None, help="Seed into an existing organization by id instead of --organization-name")
    args = parser.parse_args()
    run(
        days=args.days, loads_per_day=args.loads_per_day, rng_seed=args.rng_seed, n_power_units=args.power_units,
        organization_name=args.organization_name, organization_id=args.organization_id,
    )
```

- [ ] **Step 4: Run the tests to confirm they pass**

Run: `.venv/Scripts/pytest.exe tests/seed/test_generate.py -v`
Expected: All PASS.

- [ ] **Step 5: Run the full suite so far**

Run: `.venv/Scripts/pytest.exe -q`
Expected: All PASS (nothing outside Tasks 1-2's scope has changed yet, so no new failures should appear beyond what Task 1 already fixed).

- [ ] **Step 6: Commit**

```bash
git add src/dispatch/seed/generate.py tests/seed/__init__.py tests/seed/test_generate.py
git commit -m "feat: thread organization_id through seed/generate.py"
```

---

## Task 3: `solver/supply.py` + `solver/demand.py` — organization_id filtering + cross-tenant-leak tests

**Files:**
- Modify: `src/dispatch/solver/supply.py`
- Modify: `src/dispatch/solver/demand.py`
- Modify: `tests/solver/test_supply_demand.py`

**Interfaces:**
- Consumes: `Organization` (Task 1), `PowerUnit`/`Driver`/`Trailer`/`HosClock`/`Assignment`/`Load`/`LoadRequirement`/`Stop` all now carry `organization_id` (Task 1).
- Produces: `build_supply(session, organization_id: int, now, horizon_end) -> list[SupplyUnit]`. `build_demand(session, organization_id: int, now, horizon_end, uncovered_cost_fallback_pct_of_revenue=115) -> list[DemandLoad]`. `SupplyUnit`/`DemandLoad` themselves are unchanged (Task 1's global constraint — they're pure dataclasses). Task 4 (`solver/cycle.py`) calls both of these with an `organization_id` it receives from its own caller.

- [ ] **Step 1: Write the failing cross-tenant-leak tests (this is the actual point of this task — Testing Strategy items 2 & 3)**

Replace the full content of `tests/solver/test_supply_demand.py`:

```python
"""build_supply / build_demand against a real (SQLite-backed) session — the
DB-touching half of Milestone 4, as opposed to feasibility.py/matching.py's
pure in-memory tests. Also proves cross-tenant isolation (Testing Strategy
items 2 & 3 in docs/superpowers/specs/2026-08-23-multi-tenancy-design.md):
neither builder may ever return a row belonging to a different organization,
even when both organizations' data is present in the same query."""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType, LoadStatus, SleeperSplitState, StopType
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.organization import Organization
from dispatch.solver.demand import build_demand
from dispatch.solver.supply import build_supply

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_org(session, name):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def _make_power_unit(session, organization_id, hazmat=False):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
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
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
        seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def test_build_supply_returns_a_unit_with_its_drivers_clock_and_current_location(sqlite_session):
    org = _make_org(sqlite_session, "Carrier A")
    unit, driver = _make_power_unit(sqlite_session, org.id)

    supply_units = build_supply(sqlite_session, org.id, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert len(supply_units) == 1
    su = supply_units[0]
    assert su.power_unit_id == unit.id
    assert su.free_at == NOW
    assert su.crew_clocks[0].drive_seconds_remaining == 11 * 3600
    assert su.crew_drivers[0].driver_id == driver.id


def test_build_supply_skips_power_units_with_no_trailer(sqlite_session):
    org = _make_org(sqlite_session, "Carrier A")
    driver = Driver(organization_id=org.id, cdl_number="CDL-X", domicile_lat=0, domicile_lon=0, pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500)
    tractor = Tractor(organization_id=org.id, unit_number="T-X", cost_per_mile_cents=65)
    sqlite_session.add_all([driver, tractor])
    sqlite_session.flush()
    unit = PowerUnit(organization_id=org.id, tractor_id=tractor.id, trailer_id=None, driver_ids=[driver.id], effective_from=NOW)
    sqlite_session.add(unit)
    sqlite_session.commit()

    supply_units = build_supply(sqlite_session, org.id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert supply_units == []


def test_build_supply_never_returns_a_power_unit_belonging_to_another_organization(sqlite_session):
    """Cross-tenant-leak test (Testing Strategy item 2): org A's supply query
    must never see org B's power unit, even though both exist in the same table."""
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")
    unit_a, _ = _make_power_unit(sqlite_session, org_a.id)
    unit_b, _ = _make_power_unit(sqlite_session, org_b.id)

    supply_a = build_supply(sqlite_session, org_a.id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    supply_b = build_supply(sqlite_session, org_b.id, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert {su.power_unit_id for su in supply_a} == {unit_a.id}
    assert {su.power_unit_id for su in supply_b} == {unit_b.id}


def _make_load(session, organization_id, window_start, status=LoadStatus.NEW):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(load_id=load.id, organization_id=organization_id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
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


def test_build_demand_returns_loads_with_pickup_inside_the_horizon(sqlite_session):
    org = _make_org(sqlite_session, "Carrier A")
    load = _make_load(sqlite_session, org.id, window_start=NOW + timedelta(hours=5))

    demand = build_demand(sqlite_session, org.id, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert len(demand) == 1
    assert demand[0].load_id == load.id
    assert len(demand[0].stops) == 2
    assert demand[0].purchased_transport_cost_cents == round(150_000 * 1.15)


def test_build_demand_excludes_loads_with_pickup_outside_the_horizon(sqlite_session):
    org = _make_org(sqlite_session, "Carrier A")
    _make_load(sqlite_session, org.id, window_start=NOW + timedelta(hours=20))

    demand = build_demand(sqlite_session, org.id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert demand == []


def test_build_demand_excludes_loads_not_in_new_status(sqlite_session):
    org = _make_org(sqlite_session, "Carrier A")
    _make_load(sqlite_session, org.id, window_start=NOW + timedelta(hours=5), status=LoadStatus.CANCELLED)

    demand = build_demand(sqlite_session, org.id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    assert demand == []


def test_build_demand_never_returns_a_load_belonging_to_another_organization(sqlite_session):
    """Cross-tenant-leak test (Testing Strategy item 3): org A's demand query
    must never see org B's load, even though both exist in the same table."""
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")
    load_a = _make_load(sqlite_session, org_a.id, window_start=NOW + timedelta(hours=5))
    load_b = _make_load(sqlite_session, org_b.id, window_start=NOW + timedelta(hours=5))

    demand_a = build_demand(sqlite_session, org_a.id, now=NOW, horizon_end=NOW + timedelta(hours=12))
    demand_b = build_demand(sqlite_session, org_b.id, now=NOW, horizon_end=NOW + timedelta(hours=12))

    assert {dl.load_id for dl in demand_a} == {load_a.id}
    assert {dl.load_id for dl in demand_b} == {load_b.id}
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/solver/test_supply_demand.py -v`
Expected: FAIL — `TypeError: build_supply() takes 3 positional arguments but 4 were given` (and similarly for `build_demand`), plus `ImportError` for `Organization` not yet being importable is already resolved by Task 1, so the actual failure here is the signature mismatch.

- [ ] **Step 3: Update `solver/supply.py`**

Replace the full content of `src/dispatch/solver/supply.py`:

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

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is required and every query is filtered by it — no ambient
tenant context, ever.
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
    power_units = session.scalars(select(PowerUnit).where(PowerUnit.organization_id == organization_id)).all()
    hos_by_driver = {
        row.driver_id: row
        for row in session.scalars(select(HosClockRow).where(HosClockRow.organization_id == organization_id)).all()
    }
    drivers_by_id = {
        row.id: row for row in session.scalars(select(Driver).where(Driver.organization_id == organization_id)).all()
    }
    trailers_by_id = {
        row.id: row for row in session.scalars(select(Trailer).where(Trailer.organization_id == organization_id)).all()
    }

    supply_units: list[SupplyUnit] = []
    for pu in power_units:
        trailer = trailers_by_id.get(pu.trailer_id)
        if trailer is None:
            continue  # no trailer attached — not a usable unit of supply right now

        free_at, free_location = _project_free_state(session, organization_id, pu, now)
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
                cost_per_mile_cents=_tractor_cost_per_mile(session, organization_id, pu.tractor_id),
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


def _tractor_cost_per_mile(session: Session, organization_id: int, tractor_id: int) -> int:
    from dispatch.db.models.assets import Tractor

    tractor = session.scalars(
        select(Tractor).where(Tractor.id == tractor_id, Tractor.organization_id == organization_id)
    ).first()
    return tractor.cost_per_mile_cents if tractor is not None else 65


def _project_free_state(
    session: Session, organization_id: int, power_unit: PowerUnit, now: datetime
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
            .order_by(AssignmentStop.planned_departure.desc())
        ).first()
        if last_stop is not None:
            from dispatch.db.models.loads import Stop

            stop = session.get(Stop, last_stop.stop_id)
            return last_stop.planned_departure, LatLon(stop.lat, stop.lon)

    trailer = session.get(Trailer, power_unit.trailer_id)
    location = LatLon(trailer.current_lat, trailer.current_lon) if trailer.current_lat is not None else LatLon(0.0, 0.0)
    return now, location
```

- [ ] **Step 4: Update `solver/demand.py`**

Replace the full content of `src/dispatch/solver/demand.py`:

```python
"""Demand builder (architecture §2): loads needing coverage in the horizon —
status NEW with a first-stop pickup window that opens before the horizon ends.

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is required and every query is filtered by it — no ambient
tenant context, ever.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.enums import LoadStatus
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.hos.types import LatLon
from dispatch.solver.types import DemandLoad, StopInfo


def build_demand(
    session: Session,
    organization_id: int,
    now: datetime,
    horizon_end: datetime,
    uncovered_cost_fallback_pct_of_revenue: int = 115,
) -> list[DemandLoad]:
    """`uncovered_cost_fallback_pct_of_revenue` mirrors
    Settings.uncovered_load_cost_fallback_pct_of_revenue — passed explicitly
    rather than imported, so this module's only coupling is to the DB
    session, not to global config."""
    loads = session.scalars(
        select(Load).where(Load.status == LoadStatus.NEW, Load.organization_id == organization_id)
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

- [ ] **Step 5: Run the tests to confirm they pass**

Run: `.venv/Scripts/pytest.exe tests/solver/test_supply_demand.py -v`
Expected: All PASS, including the two new cross-tenant-leak tests.

- [ ] **Step 6: Commit**

```bash
git add src/dispatch/solver/supply.py src/dispatch/solver/demand.py tests/solver/test_supply_demand.py
git commit -m "feat: thread organization_id through build_supply/build_demand; add cross-tenant-leak tests"
```

---

## Task 4: `solver/cycle.py` — organization_id threading + cross-tenant-leak test

**Files:**
- Modify: `src/dispatch/solver/cycle.py`
- Modify: `tests/solver/test_cycle.py`

**Interfaces:**
- Consumes: `build_supply(session, organization_id, now, horizon_end)`, `build_demand(session, organization_id, now, horizon_end)` (Task 3).
- Produces: `run_dispatch_cycle(session, organization_id: int, route_provider, now, horizon_hours=12, weights=None, home_time_hard_cutoff_hours=24, mode=DispatchRunMode.SHADOW, max_workers=1) -> CycleResult`. `CycleResult` is unchanged. Every created `DispatchRun`/`DispatchDecision`/`Assignment` row now carries `organization_id`. Tasks 7 (`shadow/replay.py`) and 8 (`shadow/runner.py`) call this with an `organization_id` they receive from their own callers.

- [ ] **Step 1: Write the failing cross-tenant-leak test (Testing Strategy item 4)**

Replace the full content of `tests/solver/test_cycle.py`:

```python
"""run_dispatch_cycle: the full loop wired end to end against a real
(SQLite-backed) session — supply + demand builders, feasibility+cost for
every pair, min-cost flow, and persistence to dispatch_runs/dispatch_decisions
plus TENTATIVE assignments. Shadow mode: nothing operational is ever touched.

Also proves cross-tenant isolation end to end (Testing Strategy item 4 in
docs/superpowers/specs/2026-08-23-multi-tenancy-design.md): a cycle run for
one organization must never create an Assignment or DispatchDecision
referencing another organization's loads or power units.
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
from dispatch.db.models.organization import Organization
from dispatch.routing.stub import StubRouteProvider
from dispatch.solver.cycle import run_dispatch_cycle

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_org(session, name):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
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
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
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
    session.add(LoadRequirement(load_id=load.id, organization_id=organization_id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_run_dispatch_cycle_persists_a_run_decisions_and_tentative_assignments(sqlite_session):
    org = _make_org(sqlite_session, "Carrier A")
    unit = _make_power_unit(sqlite_session, org.id, 44.98, -93.27)
    load = _make_load(sqlite_session, org.id, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org.id, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.mode == DispatchRunMode.SHADOW
    assert run.n_units == 1
    assert run.n_loads == 1
    assert run.organization_id == org.id

    decisions = sqlite_session.query(DispatchDecision).filter_by(run_id=run.id).all()
    assert len(decisions) == 1  # exactly one (unit, load) pair was considered
    assert decisions[0].feasible is True
    assert decisions[0].chosen is True
    assert decisions[0].cost_breakdown is not None
    assert decisions[0].organization_id == org.id

    assignments = sqlite_session.query(Assignment).all()
    assert len(assignments) == 1
    assert assignments[0].load_id == load.id
    assert assignments[0].power_unit_id == unit.id
    assert assignments[0].state == AssignmentState.TENTATIVE
    assert assignments[0].created_by == "SOLVER"
    assert assignments[0].organization_id == org.id

    assert result.assignments == {load.id: unit.id}


def test_run_dispatch_cycle_logs_infeasible_pairs_too_not_just_chosen_ones(sqlite_session):
    """Invariant 4: every considered pair is logged, feasible or not."""
    org = _make_org(sqlite_session, "Carrier A")
    _make_power_unit(sqlite_session, org.id, 44.98, -93.27)  # dry van
    hazmat_load = _make_load(sqlite_session, org.id, 44.98, -93.27)
    sqlite_session.flush()
    # Make the load require an endorsement nothing in the fleet has.
    req = sqlite_session.query(LoadRequirement).filter_by(load_id=hazmat_load.id).one()
    req.required_endorsements = ["HAZMAT"]
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org.id, StubRouteProvider(), now=NOW, horizon_hours=12)

    decisions = sqlite_session.query(DispatchDecision).all()
    assert len(decisions) == 1
    assert decisions[0].feasible is False
    assert decisions[0].infeasibility_reason.value == "ENDORSEMENT"
    assert result.assignments == {}


def test_run_dispatch_cycle_never_creates_rows_referencing_another_organization(sqlite_session):
    """Cross-tenant-leak test (Testing Strategy item 4): a cycle run for
    org A must not create any Assignment or DispatchDecision that references
    org B's load or power unit, even though both organizations' data is
    present in the same tables."""
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")
    unit_a = _make_power_unit(sqlite_session, org_a.id, 44.98, -93.27)
    load_a = _make_load(sqlite_session, org_a.id, 44.98, -93.27)
    unit_b = _make_power_unit(sqlite_session, org_b.id, 44.98, -93.27)
    load_b = _make_load(sqlite_session, org_b.id, 44.98, -93.27)
    sqlite_session.commit()

    result = run_dispatch_cycle(sqlite_session, org_a.id, StubRouteProvider(), now=NOW, horizon_hours=12)

    assert result.assignments == {load_a.id: unit_a.id}

    decisions = sqlite_session.query(DispatchDecision).filter_by(run_id=result.run_id).all()
    assert all(d.organization_id == org_a.id for d in decisions)
    assert all(d.load_id != load_b.id for d in decisions)
    assert all(d.power_unit_id != unit_b.id for d in decisions)

    assignments = sqlite_session.query(Assignment).all()
    assert all(a.organization_id == org_a.id for a in assignments)
    assert all(a.load_id != load_b.id for a in assignments)
    assert all(a.power_unit_id != unit_b.id for a in assignments)
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/solver/test_cycle.py -v`
Expected: FAIL — `TypeError: run_dispatch_cycle() got multiple values for argument 'route_provider'` or similar, since `run_dispatch_cycle` doesn't yet accept `organization_id` as its second positional argument.

- [ ] **Step 3: Update `solver/cycle.py`**

Replace the full content of `src/dispatch/solver/cycle.py`:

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

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is required, passed through to build_supply/build_demand,
and stamped onto every row this function creates.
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

- [ ] **Step 4: Run the tests to confirm they pass**

Run: `.venv/Scripts/pytest.exe tests/solver/test_cycle.py -v`
Expected: All PASS, including the new cross-tenant-leak test.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/solver/cycle.py tests/solver/test_cycle.py
git commit -m "feat: thread organization_id through run_dispatch_cycle; add cross-tenant-leak test"
```

---

## Task 5: `shadow/overrides.py` + `shadow/report.py` — organization_id

**Files:**
- Modify: `src/dispatch/shadow/overrides.py`
- Modify: `src/dispatch/shadow/report.py`
- Modify: `tests/shadow/test_report_and_overrides.py`

**Interfaces:**
- Produces: `import_overrides_csv(session, organization_id: int, csv_path: str, now: datetime) -> int`. `build_disagreement_report(session, organization_id: int, run_id: int) -> list[DisagreementRow]`. `DisagreementRow` is unchanged. Task 9's `scripts/shadow_replay_demo.py` calls both with an `organization_id` it resolves via `get_or_create_organization` (Task 2).

- [ ] **Step 1: Write the failing tests**

Replace the full content of `tests/shadow/test_report_and_overrides.py`:

```python
"""Overrides CSV ingest + disagreement report — Milestone 5's gate."""
import csv
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason
from dispatch.db.models.organization import Organization
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.report import build_disagreement_report

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_org(session, name="Carrier A"):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def _make_run(session, organization_id):
    run = DispatchRun(organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=2, n_loads=1, solver_ms=5, total_cost_cents=0, mode=DispatchRunMode.SHADOW)
    session.add(run)
    session.flush()
    return run


def test_import_overrides_csv_reads_rows_with_blank_fields_as_none(sqlite_session, tmp_path):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    csv_path = tmp_path / "overrides.csv"
    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["run_id", "load_id", "solver_unit_id", "human_unit_id", "reason_code", "notes"])
        writer.writerow([run.id, 1, 7, 12, "CUSTOMER_PREFERENCE", "customer refuses truck 7"])
        writer.writerow([run.id, 2, "", 9, "", ""])

    count = import_overrides_csv(sqlite_session, org.id, str(csv_path), NOW)

    assert count == 2
    from dispatch.db.models.audit import DispatcherOverride
    rows = sqlite_session.query(DispatcherOverride).order_by(DispatcherOverride.load_id).all()
    assert rows[0].solver_unit_id == 7 and rows[0].human_unit_id == 12
    assert rows[1].solver_unit_id is None and rows[1].human_unit_id == 9
    assert all(r.organization_id == org.id for r in rows)


def test_disagreement_report_prices_a_cheaper_human_choice_as_a_missing_constraint(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    sqlite_session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=12, feasible=True, cost_cents=30000, cost_breakdown={"x": 30000}, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org.id, run.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org.id, run.id)

    assert len(report) == 1
    row = report[0]
    assert row.dollar_delta_cents == 30000 - 50000
    assert "cheaper" in row.solver_reason


def test_disagreement_report_flags_infeasible_human_choice(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    sqlite_session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    sqlite_session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=12, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, cost_cents=None, cost_breakdown=None, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org.id, run.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org.id, run.id)

    assert report[0].human_cost_cents is None
    assert "infeasible" in report[0].solver_reason
    assert "ENDORSEMENT" in report[0].solver_reason


def test_disagreement_report_never_matches_a_decision_from_another_organization(sqlite_session):
    """Cross-tenant-leak test: org B's DispatchDecision rows for the same
    run_id/load_id/power_unit_id combination (a plausible ID collision on a
    fresh, separately-numbered database) must never be picked up by org A's
    report."""
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")
    run_a = _make_run(sqlite_session, org_a.id)
    sqlite_session.add(DispatchDecision(organization_id=org_a.id, run_id=run_a.id, load_id=1, power_unit_id=7, feasible=True, cost_cents=50000, cost_breakdown={"x": 50000}, chosen=True))
    # Same run_id/load_id/power_unit_id, but a different organization.
    sqlite_session.add(DispatchDecision(organization_id=org_b.id, run_id=run_a.id, load_id=1, power_unit_id=12, feasible=True, cost_cents=1, cost_breakdown={"x": 1}, chosen=False))
    sqlite_session.commit()
    csv_row_override(sqlite_session, org_a.id, run_a.id, load_id=1, solver_unit_id=7, human_unit_id=12)

    report = build_disagreement_report(sqlite_session, org_a.id, run_a.id)

    assert len(report) == 1
    assert report[0].human_cost_cents is None  # org B's cheap decision must not be visible to org A's report


def csv_row_override(session, organization_id, run_id, load_id, solver_unit_id, human_unit_id):
    from dispatch.db.models.audit import DispatcherOverride
    session.add(DispatcherOverride(organization_id=organization_id, run_id=run_id, load_id=load_id, solver_unit_id=solver_unit_id, human_unit_id=human_unit_id, reason_code="TEST", notes=None, created_at=NOW))
    session.commit()
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_report_and_overrides.py -v`
Expected: FAIL — `TypeError` on `import_overrides_csv`/`build_disagreement_report` argument counts.

- [ ] **Step 3: Update `shadow/overrides.py`**

Replace the full content of `src/dispatch/shadow/overrides.py`:

```python
"""dispatcher_overrides ingest (Milestone 5): CSV import for now — the UI
comes later, per the build prompt. Expected columns: run_id, load_id,
solver_unit_id, human_unit_id, reason_code, notes. solver_unit_id/human_unit_id
may be blank (a load newly covered, or one the human left uncovered).

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is a required argument, not a CSV column — a CSV is
inherently one tenant's data, per the spec's recommendation.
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

- [ ] **Step 4: Update `shadow/report.py`**

Replace the full content of `src/dispatch/shadow/report.py`:

```python
"""Daily disagreement report (Milestone 5 gate): for every logged dispatcher
override, compare the solver's chosen pairing against the human's actual
pick, with the dollar delta and the solver's stated reason for the
disagreement. This is the highest-value output of shadow mode (architecture
§12) — most early disagreements are expected to be missing constraints, not
genuine solver wins.

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is required and filters every query, even though run_id
alone is already effectively tenant-scoped — belt-and-suspenders against a
run_id/load_id/power_unit_id collision across two separately-seeded tenants.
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

- [ ] **Step 5: Run the tests to confirm they pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_report_and_overrides.py -v`
Expected: All PASS, including the new cross-tenant-leak test.

- [ ] **Step 6: Commit**

```bash
git add src/dispatch/shadow/overrides.py src/dispatch/shadow/report.py tests/shadow/test_report_and_overrides.py
git commit -m "feat: thread organization_id through overrides ingest and disagreement report"
```

---

## Task 6: `shadow/metrics.py` — organization_id

**Files:**
- Modify: `src/dispatch/shadow/metrics.py`
- Modify: `tests/shadow/test_metrics.py`

**Interfaces:**
- Produces: `infeasibility_rate_by_reason(session, organization_id: int, run_id: int) -> dict[str, float]`. `coverage_rate(session, organization_id: int, run_id: int) -> float`. `projected_empty_mile_pct(session, organization_id: int, run_id: int) -> float | None`. `solver_latency_ms(session, organization_id: int, run_id: int) -> int | None`. `build_run_metrics(session, organization_id: int, run_id: int) -> RunMetrics`. `RunMetrics` is unchanged.

- [ ] **Step 1: Write the failing tests**

Replace the full content of `tests/shadow/test_metrics.py`:

```python
"""Architecture §12 reporting metrics: infeasibility rate by reason,
coverage rate, projected empty-mile %, solver latency."""
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason
from dispatch.db.models.organization import Organization
from dispatch.shadow.metrics import (
    build_run_metrics,
    coverage_rate,
    infeasibility_rate_by_reason,
    projected_empty_mile_pct,
    solver_latency_ms,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _make_org(session, name="Carrier A"):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def _make_run(session, organization_id, n_units=2, n_loads=2, solver_ms=42):
    run = DispatchRun(
        organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=n_units, n_loads=n_loads,
        solver_ms=solver_ms, total_cost_cents=0, mode=DispatchRunMode.SHADOW,
    )
    session.add(run)
    session.flush()
    return run


def test_infeasibility_rate_by_reason_groups_and_normalizes_by_total_decisions(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    session = sqlite_session
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True))
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=2, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=2, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=2, power_unit_id=2, feasible=False, infeasibility_reason=InfeasibilityReason.WEIGHT_LENGTH, chosen=False))
    session.commit()

    rates = infeasibility_rate_by_reason(session, org.id, run.id)

    assert rates == {"ENDORSEMENT": 2 / 4, "WEIGHT_LENGTH": 1 / 4}


def test_infeasibility_rate_is_empty_when_no_decisions_logged(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    assert infeasibility_rate_by_reason(sqlite_session, org.id, run.id) == {}


def test_coverage_rate_is_distinct_covered_loads_over_total_loads_on_the_run(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id, n_loads=2)
    session = sqlite_session
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True))
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=2, power_unit_id=1, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    session.commit()

    assert coverage_rate(session, org.id, run.id) == 1 / 2


def test_projected_empty_mile_pct_uses_only_chosen_decisions(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    session = sqlite_session
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=20.0, loaded_miles=80.0))
    session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=2, feasible=True, cost_cents=999, cost_breakdown={"a": 999}, chosen=False, deadhead_miles=500.0, loaded_miles=1.0))
    session.commit()

    pct = projected_empty_mile_pct(session, org.id, run.id)

    assert pct == 20.0 / 100.0  # only the chosen row counts, not the unchosen alternative


def test_projected_empty_mile_pct_is_none_when_nothing_was_chosen(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id)
    assert projected_empty_mile_pct(sqlite_session, org.id, run.id) is None


def test_solver_latency_ms_reads_from_the_run_row(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id, solver_ms=1234)
    assert solver_latency_ms(sqlite_session, org.id, run.id) == 1234


def test_build_run_metrics_assembles_all_four(sqlite_session):
    org = _make_org(sqlite_session)
    run = _make_run(sqlite_session, org.id, n_loads=1, solver_ms=99)
    sqlite_session.add(DispatchDecision(organization_id=org.id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=10.0, loaded_miles=90.0))
    sqlite_session.commit()

    metrics = build_run_metrics(sqlite_session, org.id, run.id)

    assert metrics.run_id == run.id
    assert metrics.coverage_rate == 1.0
    assert metrics.empty_mile_pct == 0.1
    assert metrics.solver_ms == 99
    assert metrics.infeasibility_rate_by_reason == {}


def test_metrics_never_mix_decisions_from_another_organization(sqlite_session):
    """Cross-tenant-leak test: org B's DispatchDecision rows must never be
    counted in org A's metrics, even under the same run_id."""
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")
    run_a = _make_run(sqlite_session, org_a.id, n_loads=1)
    sqlite_session.add(DispatchDecision(organization_id=org_a.id, run_id=run_a.id, load_id=1, power_unit_id=1, feasible=True, cost_cents=100, cost_breakdown={"a": 100}, chosen=True, deadhead_miles=10.0, loaded_miles=90.0))
    # Same run_id, different organization — must be invisible to org A's metrics.
    sqlite_session.add(DispatchDecision(organization_id=org_b.id, run_id=run_a.id, load_id=99, power_unit_id=99, feasible=False, infeasibility_reason=InfeasibilityReason.ENDORSEMENT, chosen=False))
    sqlite_session.commit()

    rates = infeasibility_rate_by_reason(sqlite_session, org_a.id, run_a.id)
    assert rates == {}  # org B's infeasible decision must not appear here
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_metrics.py -v`
Expected: FAIL — `TypeError` on the metric functions' argument counts.

- [ ] **Step 3: Update `shadow/metrics.py`**

Replace the full content of `src/dispatch/shadow/metrics.py`:

```python
"""Read-only reporting for architecture §12's metrics. Implemented as query
functions rather than literal SQL VIEW objects — same information, no extra
migration, and easier to unit test; revisit as real DB views if a BI tool
needs to query them directly later.

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is required and filters every query, even though run_id
alone is already effectively tenant-scoped — belt-and-suspenders against a
run_id collision across two separately-seeded tenants.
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
            DispatchDecision.organization_id == organization_id,
            DispatchDecision.run_id == run_id,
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
        .filter(DispatchRun.id == run_id, DispatchRun.organization_id == organization_id)
        .scalar()
        or 0
    )
    if total_loads == 0:
        return 1.0
    covered = (
        session.query(func.count(func.distinct(DispatchDecision.load_id)))
        .filter(
            DispatchDecision.organization_id == organization_id,
            DispatchDecision.run_id == run_id,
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
        .filter(DispatchRun.id == run_id, DispatchRun.organization_id == organization_id)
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

- [ ] **Step 4: Run the tests to confirm they pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_metrics.py -v`
Expected: All PASS, including the new cross-tenant-leak test.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/metrics.py tests/shadow/test_metrics.py
git commit -m "feat: thread organization_id through shadow metrics"
```

---

## Task 7: `shadow/replay.py` — organization_id

**Files:**
- Modify: `src/dispatch/shadow/replay.py`
- Modify: `tests/shadow/test_replay.py`

**Interfaces:**
- Consumes: `run_dispatch_cycle(session, organization_id, route_provider, now, ...)` (Task 4).
- Produces: `replay_day(session, organization_id: int, route_provider, day, cycles_per_day=1, horizon_hours=12, weights=None) -> list[CycleResult]`. `replay_week(session, organization_id: int, route_provider, start_day, cycles_per_day=1, horizon_hours=12, weights=None) -> list[CycleResult]`. Task 9's `scripts/shadow_replay_demo.py` calls `replay_week` with an `organization_id` it resolves via `get_or_create_organization` (Task 2).

- [ ] **Step 1: Write the failing tests**

Replace the full content of `tests/shadow/test_replay.py`:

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
from dispatch.db.models.organization import Organization
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.replay import replay_day, replay_week

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_org(session, name="Carrier A"):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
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
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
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
    session.add(LoadRequirement(load_id=load.id, organization_id=organization_id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_replay_day_runs_exactly_the_requested_number_of_cycles(sqlite_session):
    org = _make_org(sqlite_session)
    _make_power_unit(sqlite_session, org.id, 44.98, -93.27)
    _make_load(sqlite_session, org.id, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_day(sqlite_session, org.id, StubRouteProvider(), day=NOW.date(), cycles_per_day=3)

    assert len(results) == 3
    assert sqlite_session.query(DispatchRun).count() == 3
    assert all(r.n_units == 1 for r in results)


def test_replay_week_runs_seven_days_worth_of_cycles(sqlite_session):
    org = _make_org(sqlite_session)
    _make_power_unit(sqlite_session, org.id, 44.98, -93.27)
    _make_load(sqlite_session, org.id, 44.98, -93.27)
    sqlite_session.commit()

    results = replay_week(sqlite_session, org.id, StubRouteProvider(), start_day=NOW.date(), cycles_per_day=1)

    assert len(results) == 7
    assert sqlite_session.query(DispatchRun).count() == 7
    # the seeded load's pickup window is within the first day's horizon
    assert results[0].n_loads == 1
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_replay.py -v`
Expected: FAIL — `TypeError` on `replay_day`/`replay_week` argument counts.

- [ ] **Step 3: Update `shadow/replay.py`**

Replace the full content of `src/dispatch/shadow/replay.py`:

```python
"""Replay mode (Milestone 5): reprocess a historical day (or week) from
stored state — the same dispatch cycle the live runner would have executed,
useful for backtesting the solver against days whose real dispatcher
decisions are already known.

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
organization_id is required and passed straight through to
run_dispatch_cycle.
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
                session, organization_id, route_provider, start_day + timedelta(days=i),
                cycles_per_day, horizon_hours, weights,
            )
        )
    return results
```

- [ ] **Step 4: Run the tests to confirm they pass**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_replay.py -v`
Expected: All PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/replay.py tests/shadow/test_replay.py
git commit -m "feat: thread organization_id through replay_day/replay_week"
```

---

## Task 8: `shadow/runner.py` — multi-tenant loop (one process, loop over tenants)

Resolved open question: `run_forever` iterates over all tenants within **one process** (not one process per tenant) — simpler, matches the current single-process operational model, accepted per user decision during planning.

**Files:**
- Modify: `src/dispatch/shadow/runner.py`
- Test: `tests/shadow/test_runner.py` (new)

**Interfaces:**
- Consumes: `run_dispatch_cycle(session, organization_id, route_provider, now, ...)` (Task 4).
- Produces: `_run_one_tick(session_factory, route_provider, organization_ids: list[int], horizon_hours, weights) -> None` — runs exactly one cycle per organization in `organization_ids`, in order, each in its own session. `run_forever(session_factory, route_provider, organization_ids: list[int], interval_seconds=60, horizon_hours=12, weights=None) -> None` — calls `_run_one_tick` then sleeps, forever. `_run_one_tick` is extracted specifically so it's testable without mocking `time.sleep` or bounding an infinite loop.

- [ ] **Step 1: Write the failing test**

Create `tests/shadow/test_runner.py`:

```python
"""_run_one_tick: the per-tick body of run_forever, extracted so it's
testable without an infinite loop or mocking time.sleep. Proves the
multi-tenant loop runs exactly one cycle per organization, each correctly
scoped (no cross-tenant leakage between the two cycles in one tick)."""
import contextlib
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.audit import DispatchRun
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.organization import Organization
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.runner import _run_one_tick

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_org(session, name):
    org = Organization(name=name, created_at=NOW)
    session.add(org)
    session.flush()
    return org


def _make_power_unit(session, organization_id, lat, lon):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=lat, domicile_lon=lon,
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
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600, window_seconds_remaining=14 * 3600,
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
    session.add(LoadRequirement(load_id=load.id, organization_id=organization_id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=lat, lon=lon, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=2), window_end=NOW + timedelta(hours=4), service_time_minutes=30, weight_lb=20000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=lat + 1, lon=lon + 1, appointment_type=AppointmentType.WINDOW, window_start=NOW + timedelta(hours=10), window_end=NOW + timedelta(hours=14), service_time_minutes=30, weight_lb=20000))
    return load


def test_run_one_tick_runs_exactly_one_cycle_per_organization(sqlite_session):
    org_a = _make_org(sqlite_session, "Carrier A")
    org_b = _make_org(sqlite_session, "Carrier B")
    _make_power_unit(sqlite_session, org_a.id, 44.98, -93.27)
    _make_load(sqlite_session, org_a.id, 44.98, -93.27)
    _make_power_unit(sqlite_session, org_b.id, 41.8, -87.6)
    _make_load(sqlite_session, org_b.id, 41.8, -87.6)
    sqlite_session.commit()

    @contextlib.contextmanager
    def session_factory():
        yield sqlite_session

    _run_one_tick(session_factory, StubRouteProvider(), [org_a.id, org_b.id], horizon_hours=12, weights=None)

    runs = sqlite_session.query(DispatchRun).order_by(DispatchRun.id).all()
    assert len(runs) == 2
    assert {r.organization_id for r in runs} == {org_a.id, org_b.id}
    assert all(r.n_units == 1 and r.n_loads == 1 for r in runs)
```

- [ ] **Step 2: Run it to confirm it fails**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_runner.py -v`
Expected: FAIL — `ImportError: cannot import name '_run_one_tick'`.

- [ ] **Step 3: Update `shadow/runner.py`**

Replace the full content of `src/dispatch/shadow/runner.py`:

```python
"""Runs the dispatch cycle on a schedule and persists results (Milestone 5).
Shadow mode only: this changes nothing operationally, it just calls
run_dispatch_cycle repeatedly on Settings.cycle_interval_seconds — dispatchers
keep working exactly as before while dispatch_decisions accumulates the
dataset shadow mode exists to produce.

Multi-tenant per docs/superpowers/specs/2026-08-23-multi-tenancy-design.md:
one process loops over every tenant in organization_ids each tick, running
one cycle per tenant in its own session (resolved open question — the
alternative, one runner process per tenant, was considered and explicitly
not chosen for this pass: simpler to build now, matches the current
single-process operational model). _run_one_tick is split out from
run_forever specifically so the per-tick body is testable without mocking
time.sleep or bounding an infinite loop.
"""
import time
from datetime import datetime, timezone

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import DispatchRunMode
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import run_dispatch_cycle


def _run_one_tick(
    session_factory,
    route_provider: RouteProvider,
    organization_ids: list[int],
    horizon_hours: int,
    weights: CostWeights | None,
) -> None:
    for organization_id in organization_ids:
        with session_factory() as session:
            result = run_dispatch_cycle(
                session, organization_id, route_provider, now=datetime.now(timezone.utc),
                horizon_hours=horizon_hours, weights=weights, mode=DispatchRunMode.SHADOW,
            )
            print(
                f"[{datetime.now(timezone.utc).isoformat()}] org {organization_id} run {result.run_id}: "
                f"{result.n_units} units, {result.n_loads} loads, "
                f"{len(result.assignments)} covered, {result.solver_ms}ms"
            )


def run_forever(
    session_factory,
    route_provider: RouteProvider,
    organization_ids: list[int],
    interval_seconds: int = 60,
    horizon_hours: int = 12,
    weights: CostWeights | None = None,
) -> None:
    while True:
        _run_one_tick(session_factory, route_provider, organization_ids, horizon_hours, weights)
        time.sleep(interval_seconds)
```

- [ ] **Step 4: Run the test to confirm it passes**

Run: `.venv/Scripts/pytest.exe tests/shadow/test_runner.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/shadow/runner.py tests/shadow/test_runner.py
git commit -m "feat: make run_forever loop over multiple tenants in one process"
```

---

## Task 9: Update demo scripts, verify the real migration, full regression, docs

**Files:**
- Modify: `scripts/solver_latency_benchmark.py`
- Modify: `scripts/shadow_replay_demo.py`
- Modify: `README.md`
- Modify: `docs/DECISIONS.md`

**Interfaces:**
- Consumes: `get_or_create_organization(session, name)` (Task 2), the new `organization_id`-taking signatures of `build_supply`/`build_demand` (Task 3), `replay_week`/`build_run_metrics`/`import_overrides_csv`/`build_disagreement_report` (Tasks 5-7).
- Produces: nothing new — this task only wires already-built pieces together and closes out the DoD's documentation requirement. `scripts/cost_explain_demo.py` and `scripts/routing_cache_demo.py` need **no changes** — they don't touch any DB-layer function this plan modified.

- [ ] **Step 1: Update `scripts/solver_latency_benchmark.py` to resolve and pass an organization**

Edit `scripts/solver_latency_benchmark.py`. Replace the import block and `main()`:

Old:
```python
from dispatch.cost.config import CostWeights
from dispatch.db.base import SessionLocal
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.solver.demand import build_demand
from dispatch.solver.feasibility import build_internal_trip_stops
from dispatch.solver.matching import solve_assignment
from dispatch.solver.parallel import evaluate_all_pairs
from dispatch.solver.supply import build_supply
```

New:
```python
from dispatch.cost.config import CostWeights
from dispatch.db.base import SessionLocal
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.seed.generate import DEFAULT_ORGANIZATION_NAME, get_or_create_organization
from dispatch.solver.demand import build_demand
from dispatch.solver.feasibility import build_internal_trip_stops
from dispatch.solver.matching import solve_assignment
from dispatch.solver.parallel import evaluate_all_pairs
from dispatch.solver.supply import build_supply
```

Old:
```python
    with SessionLocal() as session:
        supply_units = build_supply(session, now, now + timedelta(hours=HORIZON_HOURS))
        demand_loads = build_demand(session, now, now + timedelta(hours=HORIZON_HOURS))
```

New:
```python
    with SessionLocal() as session:
        org = get_or_create_organization(session, DEFAULT_ORGANIZATION_NAME)
        session.commit()
        supply_units = build_supply(session, org.id, now, now + timedelta(hours=HORIZON_HOURS))
        demand_loads = build_demand(session, org.id, now, now + timedelta(hours=HORIZON_HOURS))
```

- [ ] **Step 2: Update `scripts/shadow_replay_demo.py` to resolve and pass an organization**

Edit `scripts/shadow_replay_demo.py`. Replace the import block:

Old:
```python
from dispatch.db.base import SessionLocal
from dispatch.db.models.audit import DispatchDecision
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.shadow.metrics import build_run_metrics
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.replay import replay_week
from dispatch.shadow.report import build_disagreement_report
```

New:
```python
from dispatch.db.base import SessionLocal
from dispatch.db.models.audit import DispatchDecision
from dispatch.routing.cache import CachedRouteProvider
from dispatch.routing.stub import StubRouteProvider
from dispatch.seed.generate import DEFAULT_ORGANIZATION_NAME, get_or_create_organization
from dispatch.shadow.metrics import build_run_metrics
from dispatch.shadow.overrides import import_overrides_csv
from dispatch.shadow.replay import replay_week
from dispatch.shadow.report import build_disagreement_report
```

Replace `main()`'s body:

Old:
```python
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
```

New:
```python
def main() -> None:
    route_provider = CachedRouteProvider(StubRouteProvider())
    now = datetime.now(timezone.utc)

    with SessionLocal() as session:
        org = get_or_create_organization(session, DEFAULT_ORGANIZATION_NAME)
        session.commit()

        results = replay_week(session, org.id, route_provider, start_day=now.date(), cycles_per_day=1)

        print(f"Replayed {len(results)} cycles (1/day for 7 days) for organization {org.id} ({org.name}).")
        for r in results:
            m = build_run_metrics(session, org.id, r.run_id)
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
            imported = import_overrides_csv(session, org.id, str(csv_path), now)
            print(f"\nImported {imported} synthetic dispatcher override(s) for run {demo_run.run_id}.")

            report = build_disagreement_report(session, org.id, demo_run.run_id)
            print(f"\nDisagreement report for run {demo_run.run_id}:")
            for row in report:
                delta = f"${row.dollar_delta_cents / 100:,.2f}" if row.dollar_delta_cents is not None else "n/a"
                print(
                    f"  load {row.load_id}: solver={row.solver_unit_id} human={row.human_unit_id} "
                    f"delta={delta} reason={row.solver_reason!r}"
                )
```

Note: `make_synthetic_overrides_csv`, its call to `session.query(DispatchDecision).filter_by(run_id=run_id, chosen=True)`, is unchanged — it operates entirely within one already-org-scoped `run_id`'s decisions, no leak risk.

- [ ] **Step 3: Run the full test suite**

Run: `.venv/Scripts/pytest.exe -q`
Expected: All tests pass (should be 106 original + the new tests added across Tasks 1-8: `test_multi_tenancy_schema.py` (4), `tests/seed/test_generate.py` (2), 2 new cross-tenant tests in `test_supply_demand.py`, 1 in `test_cycle.py`, 1 in `test_report_and_overrides.py`, 1 in `test_metrics.py`, `test_runner.py` (1) — well over 115 tests total). If anything fails, fix it before moving on — do not proceed to documentation with a red suite.

- [ ] **Step 4: (If a real Postgres is reachable) verify the migration applies cleanly up and down**

This step needs a real Postgres connection in `DATABASE_URL` — either the hosted Supabase project (see `README.md`'s Setup section and `docs/DECISIONS.md`'s "Database platform: Supabase" entry for the connection-string format) or, if that's not reachable in this environment, `scripts/devdb.py`'s embedded fallback (see `HANDOVER.md`'s Environment section and `README.md`'s "Fully-offline fallback" section). If neither is reachable in this session, skip this step and note it as unverified in the commit message / handover rather than silently skipping.

```bash
.venv/Scripts/python.exe -m alembic downgrade base
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m dispatch.seed.generate --days 1 --loads-per-day 20 --power-units 5
```

Expected: no errors; the seed script prints `Seeded organization 1 (Demo Carrier): 5 power units, 1 day(s) x 20 loads (rng_seed=42).`

- [ ] **Step 5: Add a Multi-tenancy section to `docs/DECISIONS.md`**

Append to the end of `docs/DECISIONS.md` (after the existing "Environment notes" section), matching the style of every prior milestone's section:

```markdown

## Multi-tenancy (scope pivot, 2026-08-23)

The user clarified this is a SaaS product to be sold to multiple trucking
companies, not an internal tool for one carrier — a scope pivot from the
original build prompt (`docs/dispatch-architecture-v2.md`), which assumed a
single asset-based carrier throughout. Full design in
`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`; summary of what
was decided and why:

- **Isolation model: shared tables + `organization_id` column**, not
  schema-per-tenant or database-per-tenant. Standard, cheapest-to-operate
  approach for early-stage B2B SaaS; revisit only if a specific customer
  contractually requires physical separation.
- **No ambient tenant context.** `organization_id` is an explicit parameter
  on every DB-touching function, threaded the same way `now`/`weights`/
  `route_provider` already were. Deliberate: implicit ambient context is
  exactly the kind of thing that causes cross-tenant leaks when someone
  forgets to set it.
- **`market_values` stays global** — KMA-based market pricing is industry
  data, not carrier-specific. Everything else gets `organization_id`,
  including `hos_clocks` (denormalized rather than joined through `drivers`,
  since it's queried directly and heavily in `solver/supply.py`).
- **`cdl_number`, tractor/trailer `unit_number`, and `loads.reference_number`
  became composite-unique** (`UNIQUE(organization_id, <column>)`) instead of
  globally unique — two tenants independently choosing the same
  business-facing identifier is expected, not an error.
- **Migration `0001` was edited in place**, not stacked as a new migration —
  consistent with every prior schema change in this project (see Milestone 0
  section above); the project remains pre-release with no real production
  data.
- **Resolved open questions from the spec:**
  - `run_forever` loops over all tenants within **one process** per tick
    (`_run_one_tick`), not one process per tenant. Simpler to build now;
    per-tenant process isolation is a real scaling concern but not one that
    exists yet with a single real tenant.
  - `CostWeights` stays **global** across all tenants for this pass — no
    schema or threading change. YAGNI until a second real tenant needs
    different weights.
  - Facility deduplication across tenants was accepted as a known
    simplification: two carriers serving the same physical shipper each get
    their own `facilities` row. Simpler and safer for isolation; revisit only
    if `facility_dwell_stats` accuracy across tenants ever matters.
- **Cross-tenant-leak tests, not just schema tests, are the actual
  deliverable** — every DB-touching function that changed
  (`build_supply`, `build_demand`, `run_dispatch_cycle`,
  `build_disagreement_report`, the shadow metrics functions) has a test that
  seeds two organizations and proves one tenant's query never returns the
  other's rows, not merely that the code runs.
- **Existing single-tenant seeded data keeps working as "organization 1"**:
  `seed/generate.py`'s default `--organization-name "Demo Carrier"` resolves
  (or creates) that organization via `get_or_create_organization`, which is
  organization id 1 on a fresh database.
- **Out of scope for this sub-project**, each deferred to its own future
  brainstorming pass: authentication/sessions, a dispatcher-facing UI,
  billing/subscriptions, customer self-service onboarding (CSV upload,
  ELD/TMS integration), and per-tenant configuration beyond `organization_id`
  itself.
```

- [ ] **Step 6: Update `README.md`**

Edit `README.md`'s "## Shadow mode (Milestone 5)" section — after its existing paragraph (ending "...Full detail in `docs/DECISIONS.md`.") and before "## Swapping providers later", insert a new section:

```markdown
## Multi-tenancy

Every tenant-owned table carries `organization_id` (see
`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md` for the full
design and `docs/DECISIONS.md` for the scope-pivot rationale). Every
DB-touching function — `seed/generate.py`'s seeders, `build_supply`/
`build_demand`, `run_dispatch_cycle`, the shadow-mode functions — takes an
explicit `organization_id: int` parameter; there is no ambient/session-based
tenant context anywhere in this codebase. `market_values` is the one global
(non-tenant-scoped) table, since KMA market pricing is industry data.

Seed a second tenant to see isolation in action:

```
python -m dispatch.seed.generate --organization-name "Second Carrier" --days 1 --loads-per-day 50 --power-units 10
```

`get_or_create_organization()` in `dispatch/seed/generate.py` resolves an
organization by name, creating it if it doesn't exist yet — the default
`--organization-name "Demo Carrier"` is what the existing single-tenant seed
data runs under, and becomes organization 1 on a fresh database.
```

- [ ] **Step 7: Commit**

```bash
git add scripts/solver_latency_benchmark.py scripts/shadow_replay_demo.py README.md docs/DECISIONS.md
git commit -m "docs: record the multi-tenancy scope pivot; thread organization_id through demo scripts"
```

## Definition of done (cross-check against the spec)

- [ ] Migration applies cleanly up and down (Task 1 + Task 9 Step 4).
- [ ] Existing seeded data migrates to organization 1 without data loss — verified structurally: `seed/generate.py`'s default `--organization-name "Demo Carrier"` is the first organization created on a fresh database, so it gets id 1 (Task 2).
- [ ] All service-layer functions listed in the spec take and respect `organization_id` (Tasks 2-8).
- [ ] The cross-tenant-leak tests in the spec's Testing Strategy section exist and pass: composite-uniqueness (Task 1), `build_supply`/`build_demand` (Task 3), `run_dispatch_cycle` (Task 4). Two additional leak tests beyond the spec's minimum were added for `build_disagreement_report` (Task 5) and the shadow metrics functions (Task 6), since those also read `DispatchDecision` rows directly.
- [ ] Full test suite passes (Task 9 Step 3).
- [ ] `docs/DECISIONS.md` records this as a scope pivot (Task 9 Step 5).
