# Dispatcher UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the existing shadow-mode solver into a live, agentic dispatcher — new loads get assigned automatically, drivers get emailed, and a person at the trucking company can watch it happen and override any assignment, without building a REST API layer or changing the tested solver logic.

**Architecture:** A Postgres trigger + Supabase Database Webhook fires a small Python Vercel Function on every new load; it calls the existing `run_dispatch_cycle` (unchanged) and then commits the resulting `TENTATIVE` `Assignment` rows to `COMMITTED`, sending an email per covered load. A second Python Vercel Function, on a cron schedule, re-runs the same live cycle for any organization that still has uncovered (`status=NEW`) loads — this closes the gap where driver availability isn't a real DB event. A separate Next.js app reads live data directly from Supabase (Realtime + RLS-scoped `SELECT`), and calls a third Python Vercel Function to perform an override, which is the only write path from the browser. The Python functions and the Next.js app are two independent Vercel projects (see Task 10's rationale) so neither has to solve the other's build/dependency story.

**Tech Stack:** Python 3.12 (existing `dispatch` package, extended — no new web framework in it), Flask (for the three Vercel Python Functions — Vercel's documented WSGI convention), Resend (email), PyJWT (verifying Supabase Auth tokens), Next.js (App Router) + `@supabase/supabase-js`/`@supabase/ssr` (frontend), Supabase Postgres + Auth + Realtime + Database Webhooks, Vercel (hosting + Cron).

**Spec:** `docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md` (read this first — it has the full rationale for the live/override data model, the screens, and the resolved open questions; this plan implements it as corrected during planning: the live/override record is the existing `assignments` table, not new `dispatch_decisions` columns).

## Global Constraints

- Never read `os.environ` directly in `src/dispatch/*` — all configuration goes through `dispatch.config.settings` (existing project convention, see `src/dispatch/config.py`'s docstring). Vercel Functions under `api/` are the one exception (they run outside the `dispatch` package's install context in some cases) but should still prefer importing `dispatch.config.settings` where possible.
- Migration `alembic/versions/0001_initial_schema.py` is edited in place, not stacked, per this project's established pattern (see `docs/DECISIONS.md` and the multi-tenancy plan) — the project is still pre-release.
- Every DB-touching function takes `organization_id` as an explicit parameter — no ambient tenant context (multi-tenancy design, still binding).
- Cross-tenant-leak tests are required for every new DB-touching function: seed two organizations, prove one's data never appears when scoped to the other.
- `sqlite_session`/`make_organization`/`org_id` fixtures (`tests/conftest.py`) and `StubRouteProvider` (`dispatch.routing.stub`) are the existing test infrastructure — reuse them, don't build new ones.
- Python dependencies go in `pyproject.toml`'s `[project] dependencies` (installed via the project's venv, see `HANDOVER.md`), **except** the three Vercel Python Functions under `api/`, which get their own `api/requirements.txt` (Vercel's Python builder does not read `pyproject.toml`).

---

## Task 1: Schema additions — `drivers.email`, `dispatch_runs.trigger_reason`, `assignments.state=SUPERSEDED` + `override_reason`

**Files:**
- Modify: `alembic/versions/0001_initial_schema.py`
- Modify: `src/dispatch/db/models/enums.py`
- Modify: `src/dispatch/db/models/assets.py`
- Modify: `src/dispatch/db/models/audit.py`
- Modify: `src/dispatch/db/models/assignments.py`
- Modify: `docs/erd.md`
- Test: `tests/test_models_roundtrip.py`

**Interfaces:**
- Produces: `TriggerReason` enum (`dispatch.db.models.enums`) with members `NEW_LOAD`, `BACKLOG_SWEEP`. `AssignmentState.SUPERSEDED` (new member). `Driver.email: str | None`. `DispatchRun.trigger_reason: TriggerReason`. `Assignment.override_reason: str | None`.

- [ ] **Step 1: Add `TriggerReason` enum and `SUPERSEDED` state to `enums.py`**

Edit `src/dispatch/db/models/enums.py`:

```python
__all__ = [
    "DriverPayType", "DriverStatus", "AssetStatus", "EquipmentType",
    "SleeperSplitState", "DutyStatus", "LoadStatus", "StopType",
    "AppointmentType", "AssignmentState", "DispatchRunMode", "InfeasibilityReason",
    "TriggerReason",
]
```

```python
class AssignmentState(str, enum.Enum):
    # Only TENTATIVE is produced by the solver itself (run_dispatch_cycle).
    # COMMITTED/SUPERSEDED are set by the live-agent path (dispatch.live) —
    # see that package's docstring for the TENTATIVE -> COMMITTED -> SUPERSEDED
    # lifecycle. OFFERED/EN_ROUTE/COMPLETED still await §6.3/§7 (TODOs above).
    TENTATIVE = "TENTATIVE"
    OFFERED = "OFFERED"
    COMMITTED = "COMMITTED"
    EN_ROUTE = "EN_ROUTE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    SUPERSEDED = "SUPERSEDED"


class DispatchRunMode(str, enum.Enum):
    SHADOW = "SHADOW"
    ADVISORY = "ADVISORY"
    AUTO = "AUTO"


class TriggerReason(str, enum.Enum):
    NEW_LOAD = "NEW_LOAD"
    BACKLOG_SWEEP = "BACKLOG_SWEEP"
```

- [ ] **Step 2: Add `email` to `Driver`**

Edit `src/dispatch/db/models/assets.py`, in the `Driver` class, add after `status`:

```python
    status: Mapped[DriverStatus] = mapped_column(SAEnum(DriverStatus, native_enum=False), default=DriverStatus.ACTIVE)
    email: Mapped[str | None]
```

- [ ] **Step 3: Add `trigger_reason` to `DispatchRun`**

Edit `src/dispatch/db/models/audit.py`. Update the import and add the field:

```python
from dispatch.db.models.enums import DispatchRunMode, InfeasibilityReason, TriggerReason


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
    trigger_reason: Mapped[TriggerReason] = mapped_column(
        SAEnum(TriggerReason, native_enum=False), default=TriggerReason.NEW_LOAD
    )
```

- [ ] **Step 4: Add `override_reason` to `Assignment`**

Edit `src/dispatch/db/models/assignments.py`, add after `committed_at`:

```python
    committed_at: Mapped[datetime | None]
    override_reason: Mapped[str | None]
```

- [ ] **Step 5: Edit migration `0001` in place**

In `alembic/versions/0001_initial_schema.py`, edit the `drivers` `op.create_table` call — add the `email` column after `status`:

```python
        sa.Column("status", sa.String, nullable=False, server_default="ACTIVE"),
        sa.Column("email", sa.String, nullable=True),
        sa.CheckConstraint("pay_type IN ('PER_MILE','HOURLY','PERCENTAGE')", name="ck_drivers_pay_type"),
```

Edit the `assignments` `op.create_table` call — add `override_reason` and extend the state CheckConstraint:

```python
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("override_reason", sa.String, nullable=True),
        sa.CheckConstraint(
            "state IN ('TENTATIVE','OFFERED','COMMITTED','EN_ROUTE','COMPLETED','CANCELLED','SUPERSEDED')",
            name="ck_assignments_state",
        ),
```

Edit the `dispatch_runs` `op.create_table` call — add `trigger_reason` and its CheckConstraint:

```python
        sa.Column("mode", sa.String, nullable=False),
        sa.Column("trigger_reason", sa.String, nullable=False, server_default="NEW_LOAD"),
        sa.CheckConstraint("mode IN ('SHADOW','ADVISORY','AUTO')", name="ck_dispatch_runs_mode"),
        sa.CheckConstraint("trigger_reason IN ('NEW_LOAD','BACKLOG_SWEEP')", name="ck_dispatch_runs_trigger_reason"),
```

No changes needed to `downgrade()` — these are columns on existing tables, dropped along with the table by the existing `op.drop_table` calls.

- [ ] **Step 6: Update `docs/erd.md`**

In the `DRIVERS` block, add after `string status`:

```
        string email "nullable"
```

In the `ASSIGNMENTS` block, update `state` and add `override_reason`:

```
        string state "TENTATIVE -> COMMITTED (live) -> SUPERSEDED (overridden)"
        int planned_cost_cents
        int actual_cost_cents
        string created_by
        datetime created_at
        datetime committed_at
        string override_reason "nullable"
```

In the `DISPATCH_RUNS` block, add after `string mode`:

```
        string trigger_reason "NEW_LOAD or BACKLOG_SWEEP"
```

- [ ] **Step 7: Write the round-trip test**

Read `tests/test_models_roundtrip.py` first to match its existing style (it already round-trips other models per the `organizations.name` UNIQUE fix). Add:

```python
def test_driver_email_and_dispatch_run_trigger_reason_and_assignment_override_reason_round_trip(sqlite_session, org_id):
    from datetime import datetime, timezone
    from dispatch.db.models.assets import Driver
    from dispatch.db.models.assignments import Assignment
    from dispatch.db.models.audit import DispatchRun
    from dispatch.db.models.enums import AssignmentState, DispatchRunMode, DriverPayType, TriggerReason

    now = datetime.now(timezone.utc)
    driver = Driver(
        organization_id=org_id, cdl_number="CDL-EMAIL-1", domicile_lat=0, domicile_lon=0,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500,
        email="driver@example.com",
    )
    sqlite_session.add(driver)
    sqlite_session.commit()
    assert driver.email == "driver@example.com"

    run = DispatchRun(
        organization_id=org_id, ran_at=now, horizon_end=now, n_units=0, n_loads=0,
        solver_ms=0, total_cost_cents=0, mode=DispatchRunMode.AUTO, trigger_reason=TriggerReason.BACKLOG_SWEEP,
    )
    sqlite_session.add(run)
    sqlite_session.commit()
    assert run.trigger_reason == TriggerReason.BACKLOG_SWEEP

    assignment = Assignment(
        organization_id=org_id, load_id=1, power_unit_id=1, state=AssignmentState.SUPERSEDED,
        planned_cost_cents=100, created_by="DISPATCHER:test-user", created_at=now,
        override_reason="driver requested this lane",
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()
    assert assignment.state == AssignmentState.SUPERSEDED
    assert assignment.override_reason == "driver requested this lane"
```

- [ ] **Step 8: Run the test**

Run: `.venv/Scripts/pytest.exe tests/test_models_roundtrip.py -v`
Expected: PASS, including the new test.

- [ ] **Step 9: Commit**

```bash
git add alembic/versions/0001_initial_schema.py src/dispatch/db/models/enums.py src/dispatch/db/models/assets.py src/dispatch/db/models/audit.py src/dispatch/db/models/assignments.py docs/erd.md tests/test_models_roundtrip.py
git commit -m "feat: add drivers.email, dispatch_runs.trigger_reason, assignments SUPERSEDED state + override_reason"
```

---

## Task 2: Thread `trigger_reason` through `run_dispatch_cycle`

**Files:**
- Modify: `src/dispatch/solver/cycle.py`
- Test: `tests/solver/test_cycle.py`

**Interfaces:**
- Consumes: `TriggerReason` (Task 1).
- Produces: `run_dispatch_cycle(..., trigger_reason: TriggerReason = TriggerReason.NEW_LOAD)` — every existing caller keeps working unchanged (default preserves current behavior).

- [ ] **Step 1: Write the failing test**

Add to `tests/solver/test_cycle.py` (it already imports `DispatchRun`; add `TriggerReason` to its enum import line):

```python
def test_run_dispatch_cycle_records_the_given_trigger_reason(sqlite_session, org_id):
    from dispatch.db.models.enums import TriggerReason

    unit, driver = _make_power_unit(sqlite_session, org_id)
    load = _make_load(sqlite_session, org_id, window_start=NOW + timedelta(hours=1))

    result = run_dispatch_cycle(
        sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12,
        trigger_reason=TriggerReason.BACKLOG_SWEEP,
    )

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.trigger_reason == TriggerReason.BACKLOG_SWEEP


def test_run_dispatch_cycle_defaults_trigger_reason_to_new_load(sqlite_session, org_id):
    from dispatch.db.models.enums import TriggerReason

    result = run_dispatch_cycle(sqlite_session, org_id, StubRouteProvider(), now=NOW, horizon_hours=12)

    run = sqlite_session.get(DispatchRun, result.run_id)
    assert run.trigger_reason == TriggerReason.NEW_LOAD
```

(If `_make_power_unit`/`_make_load` aren't already in this file, reuse the ones from `tests/solver/test_supply_demand.py` verbatim — they're already duplicated per-file in this codebase's established convention.)

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/solver/test_cycle.py -k trigger_reason -v`
Expected: FAIL with `TypeError: run_dispatch_cycle() got an unexpected keyword argument 'trigger_reason'`

- [ ] **Step 3: Implement**

Edit `src/dispatch/solver/cycle.py`:

```python
from dispatch.db.models.enums import AssignmentState, DispatchRunMode, TriggerReason
```

```python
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
    trigger_reason: TriggerReason = TriggerReason.NEW_LOAD,
) -> CycleResult:
```

```python
    run = DispatchRun(
        organization_id=organization_id, ran_at=now, horizon_end=horizon_end, n_units=len(supply_units),
        n_loads=len(demand_loads), solver_ms=solver_ms, total_cost_cents=result.total_cost_cents, mode=mode,
        trigger_reason=trigger_reason,
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/solver/test_cycle.py -v`
Expected: PASS, all tests in this file including the two new ones and the pre-existing ones (default behavior unchanged).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/solver/cycle.py tests/solver/test_cycle.py
git commit -m "feat: thread trigger_reason through run_dispatch_cycle"
```

---

## Task 3: New Settings fields and dependencies (`resend`, `PyJWT`)

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/dispatch/config.py`
- Modify: `example.env`

**Interfaces:**
- Produces: `settings.resend_api_key: str | None`, `settings.resend_from_address: str`, `settings.supabase_jwt_secret: str | None` — consumed by Tasks 5, 8, 13.

- [ ] **Step 1: Add dependencies**

Edit `pyproject.toml`'s `dependencies` list:

```toml
dependencies = [
    "fastapi>=0.115",
    "uvicorn[standard]>=0.32",
    "sqlalchemy>=2.0",
    "alembic>=1.13",
    "psycopg[binary]>=3.2",
    "pydantic>=2.9",
    "pydantic-settings>=2.5",
    "ortools>=9.11",
    "python-dotenv>=1.0",
    "httpx>=0.27",
    "h3>=4.1",
    "resend>=2.4",
    "PyJWT>=2.9",
]
```

- [ ] **Step 2: Install**

Run: `.venv/Scripts/pip.exe install -e .`
Expected: `resend` and `PyJWT` install successfully alongside the existing deps.

- [ ] **Step 3: Add Settings fields**

Edit `src/dispatch/config.py`:

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://dispatch:dispatch@localhost:5432/dispatch"

    # Milestone 4 defaults — see docs/DECISIONS.md for provenance of each.
    planning_horizon_hours: int = 12
    cycle_interval_seconds: int = 60
    uncovered_load_cost_fallback_pct_of_revenue: int = 115  # used only if purchased_transport_cost_cents is null
    home_time_hard_cutoff_hours: int = 24

    # Dispatcher UI (docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md)
    resend_api_key: str | None = None
    resend_from_address: str = "dispatch@example.com"  # replace with a domain verified in Resend before going live
    supabase_jwt_secret: str | None = None  # Supabase project Settings > API > JWT Secret; verifies api/dispatch_override.py callers
```

- [ ] **Step 4: Document the new env vars**

Edit `example.env`, append:

```
# Dispatcher UI (docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md).
# Resend: https://resend.com/api-keys. From-address must be on a domain
# verified in your Resend account, not the example.com placeholder below.
RESEND_API_KEY=
RESEND_FROM_ADDRESS=dispatch@example.com

# Supabase project Settings > API > JWT Secret — used by api/dispatch_override.py
# (a separate Vercel project, see Task 10) to verify the caller's Supabase
# Auth session before resolving their organization_id.
SUPABASE_JWT_SECRET=
```

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml src/dispatch/config.py example.env
git commit -m "feat: add resend/PyJWT dependencies and dispatcher UI settings"
```

---

## Task 4: `dispatch/live/commit.py` — commit covered assignments

**Files:**
- Create: `src/dispatch/live/__init__.py`
- Create: `src/dispatch/live/commit.py`
- Test: `tests/live/test_commit.py`
- Test: `tests/live/__init__.py`

**Interfaces:**
- Consumes: `Assignment`, `AssignmentState` (existing). `Load`, `LoadStatus` (existing).
- Produces: `commit_covered_assignments(session: Session, organization_id: int, assignments_by_load: dict[int, int], now: datetime) -> list[Assignment]` — for each `load_id -> power_unit_id` pair, finds the `TENTATIVE` `Assignment` `run_dispatch_cycle` already wrote, transitions it to `COMMITTED`, sets the `Load.status` to `COVERED`. Used by Task 6 (`agent.py`).

- [ ] **Step 1: Create the package**

Create `src/dispatch/live/__init__.py`:

```python
"""Live-agent path: turns a run_dispatch_cycle result into the real operational
plan (assignments.state TENTATIVE -> COMMITTED), notifies drivers, and handles
human overrides. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.

run_dispatch_cycle itself is unchanged and untouched by this package — it
already writes a TENTATIVE Assignment per covered load in every mode. This
package's job is entirely in what happens after: committing, notifying, and
superseding, none of which the solver needs to know about.
"""
```

Create `tests/live/__init__.py` (empty file, matches every other `tests/*/` subpackage).

- [ ] **Step 2: Write the failing test**

Create `tests/live/test_commit.py`:

```python
"""dispatch.live.commit — transitioning run_dispatch_cycle's TENTATIVE
Assignment rows to COMMITTED and marking the Load covered."""
from datetime import datetime, timedelta, timezone

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import AssignmentState, DriverPayType, EquipmentType, LoadStatus, StopType, AppointmentType
from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.db.models.enums import SleeperSplitState, DutyStatus, DriverStatus
from dispatch.live.commit import commit_covered_assignments

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=44.9, current_lon=-93.2)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600,
        window_seconds_remaining=14 * 3600, seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def _make_load(session, organization_id, status=LoadStatus.NEW):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3), service_time_minutes=60, weight_lb=10000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=5), window_end=NOW + timedelta(hours=7), service_time_minutes=60, weight_lb=10000))
    session.commit()
    return load


def test_commit_covered_assignments_transitions_tentative_to_committed_and_covers_the_load(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)
    load = _make_load(sqlite_session, org_id)
    assignment = Assignment(
        organization_id=org_id, load_id=load.id, power_unit_id=unit.id, state=AssignmentState.TENTATIVE,
        planned_cost_cents=100_000, created_by="SOLVER", created_at=NOW,
    )
    sqlite_session.add(assignment)
    sqlite_session.commit()

    committed = commit_covered_assignments(sqlite_session, org_id, {load.id: unit.id}, NOW)

    assert len(committed) == 1
    assert committed[0].id == assignment.id
    assert committed[0].state == AssignmentState.COMMITTED
    assert committed[0].committed_at == NOW
    sqlite_session.refresh(load)
    assert load.status == LoadStatus.COVERED


def test_commit_covered_assignments_never_touches_another_organizations_assignment(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    unit_a, _ = _make_power_unit(sqlite_session, org_a)
    unit_b, _ = _make_power_unit(sqlite_session, org_b)
    load_a = _make_load(sqlite_session, org_a)
    load_b = _make_load(sqlite_session, org_b)
    assignment_a = Assignment(organization_id=org_a, load_id=load_a.id, power_unit_id=unit_a.id, state=AssignmentState.TENTATIVE, planned_cost_cents=1, created_by="SOLVER", created_at=NOW)
    assignment_b = Assignment(organization_id=org_b, load_id=load_b.id, power_unit_id=unit_b.id, state=AssignmentState.TENTATIVE, planned_cost_cents=1, created_by="SOLVER", created_at=NOW)
    sqlite_session.add_all([assignment_a, assignment_b])
    sqlite_session.commit()

    commit_covered_assignments(sqlite_session, org_a, {load_a.id: unit_a.id}, NOW)

    sqlite_session.refresh(assignment_b)
    assert assignment_b.state == AssignmentState.TENTATIVE
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_commit.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.commit'`

- [ ] **Step 4: Implement**

Create `src/dispatch/live/commit.py`:

```python
"""Transitions the TENTATIVE Assignment rows run_dispatch_cycle already wrote
into the real operational plan. This is the only place assignments.state
moves from TENTATIVE to COMMITTED — see dispatch.live's package docstring."""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import AssignmentState, LoadStatus
from dispatch.db.models.loads import Load


def commit_covered_assignments(
    session: Session, organization_id: int, assignments_by_load: dict[int, int], now: datetime
) -> list[Assignment]:
    """For each load_id -> power_unit_id pair (a CycleResult.assignments dict),
    finds the TENTATIVE Assignment run_dispatch_cycle wrote for it, commits it,
    and marks the Load covered so build_demand stops considering it. Scoped
    to organization_id throughout — never touches another tenant's rows."""
    committed: list[Assignment] = []
    for load_id, power_unit_id in assignments_by_load.items():
        assignment = session.scalars(
            select(Assignment).where(
                Assignment.organization_id == organization_id,
                Assignment.load_id == load_id,
                Assignment.power_unit_id == power_unit_id,
                Assignment.state == AssignmentState.TENTATIVE,
            )
        ).one()
        assignment.state = AssignmentState.COMMITTED
        assignment.committed_at = now

        load = session.get(Load, load_id)
        load.status = LoadStatus.COVERED

        committed.append(assignment)

    session.commit()
    return committed
```

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_commit.py -v`
Expected: PASS, both tests.

- [ ] **Step 6: Commit**

```bash
git add src/dispatch/live/__init__.py src/dispatch/live/commit.py tests/live/__init__.py tests/live/test_commit.py
git commit -m "feat: add dispatch.live.commit for TENTATIVE->COMMITTED assignment transitions"
```

---

## Task 5: `dispatch/live/notify.py` — driver assignment email

**Files:**
- Create: `src/dispatch/live/notify.py`
- Test: `tests/live/test_notify.py`

**Interfaces:**
- Consumes: `settings.resend_api_key`, `settings.resend_from_address` (Task 3). `Load`, `Assignment` (existing).
- Produces: `send_assignment_email(emails: list[str], load: Load, assignment: Assignment) -> bool` — returns `True` only if every email in `emails` sent without raising; `False` (never raises) if `emails` is empty, `resend_api_key` isn't configured, or any send fails. Used by Task 6 (`agent.py`).

- [ ] **Step 1: Write the failing test**

Create `tests/live/test_notify.py`:

```python
"""dispatch.live.notify — sending the driver assignment email via Resend.
Mocks resend.Emails.send so this suite never makes a network call."""
from datetime import datetime, timezone
from unittest.mock import patch

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.enums import AssignmentState
from dispatch.db.models.loads import Load
from dispatch.live.notify import send_assignment_email

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _load_and_assignment():
    load = Load(id=1, organization_id=1, reference_number="L-1", revenue_cents=100_000, created_at=NOW)
    assignment = Assignment(
        id=1, organization_id=1, load_id=1, power_unit_id=1, state=AssignmentState.COMMITTED,
        planned_cost_cents=90_000, created_by="SOLVER", created_at=NOW,
    )
    return load, assignment


def test_send_assignment_email_returns_true_when_every_send_succeeds():
    load, assignment = _load_and_assignment()
    with patch("dispatch.live.notify.settings") as mock_settings, patch("dispatch.live.notify.resend") as mock_resend:
        mock_settings.resend_api_key = "test-key"
        mock_settings.resend_from_address = "dispatch@example.com"
        mock_resend.Emails.send.return_value = {"id": "email-1"}

        result = send_assignment_email(["driver@example.com"], load, assignment)

    assert result is True
    mock_resend.Emails.send.assert_called_once()
    call_kwargs = mock_resend.Emails.send.call_args[0][0]
    assert call_kwargs["to"] == ["driver@example.com"]
    assert "L-1" in call_kwargs["subject"]


def test_send_assignment_email_returns_false_when_no_emails():
    load, assignment = _load_and_assignment()
    with patch("dispatch.live.notify.settings") as mock_settings:
        mock_settings.resend_api_key = "test-key"
        assert send_assignment_email([], load, assignment) is False


def test_send_assignment_email_returns_false_when_resend_not_configured():
    load, assignment = _load_and_assignment()
    with patch("dispatch.live.notify.settings") as mock_settings:
        mock_settings.resend_api_key = None
        assert send_assignment_email(["driver@example.com"], load, assignment) is False


def test_send_assignment_email_returns_false_and_does_not_raise_on_send_failure():
    load, assignment = _load_and_assignment()
    with patch("dispatch.live.notify.settings") as mock_settings, patch("dispatch.live.notify.resend") as mock_resend:
        mock_settings.resend_api_key = "test-key"
        mock_settings.resend_from_address = "dispatch@example.com"
        mock_resend.Emails.send.side_effect = Exception("Resend API error")

        result = send_assignment_email(["driver@example.com"], load, assignment)

    assert result is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_notify.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.notify'`

- [ ] **Step 3: Implement**

Create `src/dispatch/live/notify.py`:

```python
"""Emails the driver(s) on a power unit once their Assignment is committed.
Never raises — a failed or skipped notification does not undo a live
assignment (see the spec's Error handling section); the caller decides how
to surface a False return (a badge in the UI, not a retry-and-block)."""
import resend

from dispatch.config import settings
from dispatch.db.models.assignments import Assignment
from dispatch.db.models.loads import Load


def send_assignment_email(emails: list[str], load: Load, assignment: Assignment) -> bool:
    if not emails or not settings.resend_api_key:
        return False

    resend.api_key = settings.resend_api_key
    try:
        for email in emails:
            resend.Emails.send({
                "from": settings.resend_from_address,
                "to": [email],
                "subject": f"New load assigned: {load.reference_number}",
                "html": (
                    f"<p>You've been assigned load <strong>{load.reference_number}</strong>.</p>"
                    f"<p>Planned cost: ${assignment.planned_cost_cents / 100:.2f}</p>"
                ),
            })
    except Exception:
        return False
    return True
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_notify.py -v`
Expected: PASS, all four tests.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/live/notify.py tests/live/test_notify.py
git commit -m "feat: add dispatch.live.notify for driver assignment emails"
```

---

## Task 6: `dispatch/live/agent.py` — the live cycle

**Files:**
- Create: `src/dispatch/live/agent.py`
- Test: `tests/live/test_agent.py`

**Interfaces:**
- Consumes: `run_dispatch_cycle(..., trigger_reason=...)` (Task 2), `commit_covered_assignments` (Task 4), `send_assignment_email` (Task 5).
- Produces: `run_live_cycle(session, organization_id, route_provider, now, trigger_reason, weights=None, horizon_hours=12) -> LiveCycleResult` — `LiveCycleResult(run_id, committed_assignments, uncovered_load_ids, notified_load_ids, notify_failed_load_ids)`. Used by Task 10 (webhook function) and Task 9 (backlog sweep).

- [ ] **Step 1: Write the failing test**

Create `tests/live/test_agent.py`:

```python
"""dispatch.live.agent — run_dispatch_cycle + commit + notify, end to end.

_make_power_unit/_make_load are duplicated here rather than imported from
tests/live/test_commit.py — this project's `tests/` has no top-level
__init__.py (only its subpackages do), so a `from tests.live.test_commit
import ...` cross-file import doesn't resolve under pytest's default
rootdir-relative collection. Matches the established convention already used
throughout this codebase (e.g. tests/solver/test_supply_demand.py and
tests/solver/test_cycle.py each duplicate their own copies too)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import (
    AppointmentType, AssignmentState, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType, TriggerReason,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.live.agent import run_live_cycle
from dispatch.routing.stub import StubRouteProvider

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=44.9, current_lon=-93.2)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600,
        window_seconds_remaining=14 * 3600, seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def _make_load(session, organization_id, status=LoadStatus.NEW):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3), service_time_minutes=60, weight_lb=10000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=5), window_end=NOW + timedelta(hours=7), service_time_minutes=60, weight_lb=10000))
    session.commit()
    return load


def test_run_live_cycle_commits_a_covered_load_and_sends_email(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)
    driver.email = "driver@example.com"
    sqlite_session.commit()
    load = _make_load(sqlite_session, org_id)

    with patch("dispatch.live.agent.send_assignment_email", return_value=True) as mock_send:
        result = run_live_cycle(
            sqlite_session, org_id, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD,
        )

    assert len(result.committed_assignments) == 1
    assert result.committed_assignments[0].state == AssignmentState.COMMITTED
    assert result.uncovered_load_ids == []
    assert result.notified_load_ids == [load.id]
    assert result.notify_failed_load_ids == []
    mock_send.assert_called_once()
    sent_emails = mock_send.call_args[0][0]
    assert sent_emails == ["driver@example.com"]


def test_run_live_cycle_leaves_an_unassignable_load_uncovered_with_no_email(sqlite_session, org_id):
    # No power unit seeded at all -> the one load can never be covered.
    load = _make_load(sqlite_session, org_id)

    with patch("dispatch.live.agent.send_assignment_email") as mock_send:
        result = run_live_cycle(
            sqlite_session, org_id, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD,
        )

    assert result.committed_assignments == []
    assert result.uncovered_load_ids == [load.id]
    mock_send.assert_not_called()
    sqlite_session.refresh(load)
    assert load.status == LoadStatus.NEW


def test_run_live_cycle_tracks_notify_failure_without_failing_the_cycle(sqlite_session, org_id):
    unit, driver = _make_power_unit(sqlite_session, org_id)
    driver.email = "driver@example.com"
    sqlite_session.commit()
    load = _make_load(sqlite_session, org_id)

    with patch("dispatch.live.agent.send_assignment_email", return_value=False):
        result = run_live_cycle(
            sqlite_session, org_id, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD,
        )

    assert len(result.committed_assignments) == 1  # assignment still committed
    assert result.notify_failed_load_ids == [load.id]
    assert result.notified_load_ids == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_agent.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.agent'`

- [ ] **Step 3: Implement**

Create `src/dispatch/live/agent.py`:

```python
"""The live-agent entrypoint: run_dispatch_cycle -> commit covered loads ->
email their drivers. This is what api/dispatch_agent.py (the new-load
webhook) and dispatch.live.sweep (the backlog sweep) both call — see the
spec's Architecture section for why both funnel through here rather than
duplicating the commit+notify logic."""
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.cost.config import CostWeights
from dispatch.db.models.assets import Driver, PowerUnit
from dispatch.db.models.audit import DispatchDecision
from dispatch.db.models.enums import DispatchRunMode, TriggerReason
from dispatch.db.models.loads import Load
from dispatch.live.commit import commit_covered_assignments
from dispatch.live.notify import send_assignment_email
from dispatch.routing.provider import RouteProvider
from dispatch.solver.cycle import run_dispatch_cycle


@dataclass(frozen=True)
class LiveCycleResult:
    run_id: int
    committed_assignments: list  # list[Assignment]
    uncovered_load_ids: list[int]
    notified_load_ids: list[int]
    notify_failed_load_ids: list[int]


def run_live_cycle(
    session: Session,
    organization_id: int,
    route_provider: RouteProvider,
    now: datetime,
    trigger_reason: TriggerReason,
    weights: CostWeights | None = None,
    horizon_hours: int = 12,
) -> LiveCycleResult:
    cycle_result = run_dispatch_cycle(
        session, organization_id, route_provider, now, horizon_hours=horizon_hours, weights=weights,
        mode=DispatchRunMode.AUTO, trigger_reason=trigger_reason,
    )

    committed = commit_covered_assignments(session, organization_id, cycle_result.assignments, now)

    considered_load_ids = set(
        session.scalars(
            select(DispatchDecision.load_id).where(
                DispatchDecision.organization_id == organization_id,
                DispatchDecision.run_id == cycle_result.run_id,
            )
        )
    )
    covered_load_ids = set(cycle_result.assignments.keys())
    uncovered_load_ids = sorted(considered_load_ids - covered_load_ids)

    notified_load_ids: list[int] = []
    notify_failed_load_ids: list[int] = []
    for assignment in committed:
        load = session.get(Load, assignment.load_id)
        power_unit = session.get(PowerUnit, assignment.power_unit_id)
        drivers = session.scalars(
            select(Driver).where(Driver.id.in_(power_unit.driver_ids), Driver.organization_id == organization_id)
        ).all()
        emails = [d.email for d in drivers if d.email]
        if send_assignment_email(emails, load, assignment):
            notified_load_ids.append(load.id)
        else:
            notify_failed_load_ids.append(load.id)

    return LiveCycleResult(
        run_id=cycle_result.run_id,
        committed_assignments=committed,
        uncovered_load_ids=uncovered_load_ids,
        notified_load_ids=notified_load_ids,
        notify_failed_load_ids=notify_failed_load_ids,
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_agent.py -v`
Expected: PASS, all three tests.

- [ ] **Step 5: Write and run the cross-tenant test**

Add to `tests/live/test_agent.py`:

```python
def test_run_live_cycle_never_commits_or_notifies_for_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    unit_a, driver_a = _make_power_unit(sqlite_session, org_a)
    driver_a.email = "a@example.com"
    unit_b, driver_b = _make_power_unit(sqlite_session, org_b)
    driver_b.email = "b@example.com"
    sqlite_session.commit()
    load_a = _make_load(sqlite_session, org_a)
    _make_load(sqlite_session, org_b)

    with patch("dispatch.live.agent.send_assignment_email", return_value=True) as mock_send:
        result = run_live_cycle(sqlite_session, org_a, StubRouteProvider(), now=NOW, trigger_reason=TriggerReason.NEW_LOAD)

    assert result.committed_assignments[0].load_id == load_a.id
    mock_send.assert_called_once_with(["a@example.com"], load_a, result.committed_assignments[0])
```

Run: `.venv/Scripts/pytest.exe tests/live/test_agent.py -v`
Expected: PASS, all four tests.

- [ ] **Step 6: Commit**

```bash
git add src/dispatch/live/agent.py tests/live/test_agent.py
git commit -m "feat: add dispatch.live.agent, the live dispatch cycle entrypoint"
```

---

## Task 7: `dispatch/live/alternatives.py` — ranked alternatives for the override panel

**Files:**
- Create: `src/dispatch/live/alternatives.py`
- Test: `tests/live/test_alternatives.py`

**Interfaces:**
- Consumes: `DispatchDecision` (existing).
- Produces: `ranked_alternatives(session, organization_id, run_id, load_id) -> list[DispatchDecision]` — feasible, not-chosen decisions for that run/load, cheapest first. The Next.js override panel (Task 18) reads the same data directly via an RLS-scoped Supabase query rather than calling this function (no Python round-trip needed for a read that RLS already scopes correctly) — this module exists as the single, tested definition of "ranked alternatives" so the two implementations can be diffed against each other if they ever need to be reconciled, and as the natural place to route that read through Python later if the filtering logic grows past what's comfortable to duplicate in TypeScript.

- [ ] **Step 1: Write the failing test**

Create `tests/live/test_alternatives.py`:

```python
"""dispatch.live.alternatives — ranked feasible alternatives for one load's run."""
from datetime import datetime, timezone

from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import DispatchRunMode, TriggerReason
from dispatch.live.alternatives import ranked_alternatives

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_run(session, organization_id):
    run = DispatchRun(
        organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=3, n_loads=1,
        solver_ms=1, total_cost_cents=1, mode=DispatchRunMode.AUTO, trigger_reason=TriggerReason.NEW_LOAD,
    )
    session.add(run)
    session.commit()
    return run


def test_ranked_alternatives_excludes_the_chosen_pair_and_infeasible_pairs_sorted_by_cost(sqlite_session, org_id):
    run = _make_run(sqlite_session, org_id)
    sqlite_session.add_all([
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=1, feasible=True, chosen=True, cost_cents=1000),
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=2, feasible=True, chosen=False, cost_cents=1200),
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=3, feasible=True, chosen=False, cost_cents=1100),
        DispatchDecision(organization_id=org_id, run_id=run.id, load_id=1, power_unit_id=4, feasible=False, chosen=False, cost_cents=None),
    ])
    sqlite_session.commit()

    alternatives = ranked_alternatives(sqlite_session, org_id, run.id, load_id=1)

    assert [d.power_unit_id for d in alternatives] == [3, 2]


def test_ranked_alternatives_never_returns_another_organizations_decisions(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run_a = _make_run(sqlite_session, org_a)
    run_b = _make_run(sqlite_session, org_b)
    sqlite_session.add_all([
        DispatchDecision(organization_id=org_a, run_id=run_a.id, load_id=1, power_unit_id=1, feasible=True, chosen=False, cost_cents=1000),
        DispatchDecision(organization_id=org_b, run_id=run_b.id, load_id=1, power_unit_id=2, feasible=True, chosen=False, cost_cents=1000),
    ])
    sqlite_session.commit()

    alternatives = ranked_alternatives(sqlite_session, org_a, run_a.id, load_id=1)

    assert [d.power_unit_id for d in alternatives] == [1]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_alternatives.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.alternatives'`

- [ ] **Step 3: Implement**

Create `src/dispatch/live/alternatives.py`:

```python
"""Ranked feasible alternatives for the override panel — every other pairing
the solver considered for this load in this run, cheapest first. Not
shadow/report.py's build_disagreement_report, which is a different,
retrospective CSV-override report (see that module's docstring)."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.audit import DispatchDecision


def ranked_alternatives(
    session: Session, organization_id: int, run_id: int, load_id: int
) -> list[DispatchDecision]:
    return list(
        session.scalars(
            select(DispatchDecision)
            .where(
                DispatchDecision.organization_id == organization_id,
                DispatchDecision.run_id == run_id,
                DispatchDecision.load_id == load_id,
                DispatchDecision.feasible.is_(True),
                DispatchDecision.chosen.is_(False),
            )
            .order_by(DispatchDecision.cost_cents.asc())
        )
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_alternatives.py -v`
Expected: PASS, both tests.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/live/alternatives.py tests/live/test_alternatives.py
git commit -m "feat: add dispatch.live.alternatives for the override panel's ranked list"
```

---

## Task 8: `dispatch/live/override.py` — the human override write path

**Files:**
- Create: `src/dispatch/live/override.py`
- Test: `tests/live/test_override.py`

**Interfaces:**
- Consumes: `DispatchDecision`, `Assignment`, `AssignmentState` (existing).
- Produces: `override_assignment(session, organization_id, user_id, run_id, load_id, decision_id, now, reason=None) -> Assignment`. Raises `OverrideValidationError` if the decision doesn't belong to `organization_id`/`run_id`/`load_id`, or isn't feasible. Used by Task 13 (`api/dispatch_override.py`).

- [ ] **Step 1: Write the failing test**

Create `tests/live/test_override.py`:

```python
"""dispatch.live.override — a human overriding the agent's live assignment.
Mirrors shadow/overrides.py's org-ownership validation, but raises rather
than silently skipping, since this is a single authenticated write, not a
best-effort batch import (see that module's docstring for the distinction)."""
from datetime import datetime, timezone

import pytest

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.audit import DispatchDecision, DispatchRun
from dispatch.db.models.enums import AssignmentState, DispatchRunMode, TriggerReason
from dispatch.live.override import OverrideValidationError, override_assignment

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _seed_run_with_decisions(session, organization_id, load_id=1):
    run = DispatchRun(
        organization_id=organization_id, ran_at=NOW, horizon_end=NOW, n_units=2, n_loads=1,
        solver_ms=1, total_cost_cents=1, mode=DispatchRunMode.AUTO, trigger_reason=TriggerReason.NEW_LOAD,
    )
    session.add(run)
    session.flush()
    chosen = DispatchDecision(organization_id=organization_id, run_id=run.id, load_id=load_id, power_unit_id=1, feasible=True, chosen=True, cost_cents=1000)
    alternative = DispatchDecision(organization_id=organization_id, run_id=run.id, load_id=load_id, power_unit_id=2, feasible=True, chosen=False, cost_cents=1100)
    infeasible = DispatchDecision(organization_id=organization_id, run_id=run.id, load_id=load_id, power_unit_id=3, feasible=False, chosen=False, cost_cents=None)
    session.add_all([chosen, alternative, infeasible])
    session.flush()
    original_assignment = Assignment(
        organization_id=organization_id, load_id=load_id, power_unit_id=1, state=AssignmentState.COMMITTED,
        planned_cost_cents=1000, created_by="SOLVER", created_at=NOW, committed_at=NOW,
    )
    session.add(original_assignment)
    session.commit()
    return run, alternative, infeasible, original_assignment


def test_override_assignment_supersedes_the_original_and_commits_the_alternative(sqlite_session, org_id):
    run, alternative, _, original = _seed_run_with_decisions(sqlite_session, org_id)

    new_assignment = override_assignment(
        sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1,
        decision_id=alternative.id, now=NOW, reason="driver requested this lane",
    )

    assert new_assignment.power_unit_id == 2
    assert new_assignment.state == AssignmentState.COMMITTED
    assert new_assignment.created_by == "DISPATCHER:user-123"
    assert new_assignment.override_reason == "driver requested this lane"
    sqlite_session.refresh(original)
    assert original.state == AssignmentState.SUPERSEDED


def test_override_assignment_reason_is_optional(sqlite_session, org_id):
    run, alternative, _, _ = _seed_run_with_decisions(sqlite_session, org_id)

    new_assignment = override_assignment(
        sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1, decision_id=alternative.id, now=NOW,
    )

    assert new_assignment.override_reason is None


def test_override_assignment_rejects_an_infeasible_decision(sqlite_session, org_id):
    run, _, infeasible, _ = _seed_run_with_decisions(sqlite_session, org_id)

    with pytest.raises(OverrideValidationError):
        override_assignment(sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1, decision_id=infeasible.id, now=NOW)


def test_override_assignment_rejects_a_decision_from_another_organization(sqlite_session, make_organization):
    org_a = make_organization("Org A")
    org_b = make_organization("Org B")
    run_a, _, _, _ = _seed_run_with_decisions(sqlite_session, org_a)
    run_b, alternative_b, _, _ = _seed_run_with_decisions(sqlite_session, org_b)

    with pytest.raises(OverrideValidationError):
        override_assignment(sqlite_session, org_a, user_id="user-123", run_id=run_a.id, load_id=1, decision_id=alternative_b.id, now=NOW)


def test_override_assignment_rejects_a_decision_from_a_different_run_or_load(sqlite_session, org_id):
    run, alternative, _, _ = _seed_run_with_decisions(sqlite_session, org_id, load_id=1)
    other_run, other_alternative, _, _ = _seed_run_with_decisions(sqlite_session, org_id, load_id=2)

    with pytest.raises(OverrideValidationError):
        override_assignment(sqlite_session, org_id, user_id="user-123", run_id=run.id, load_id=1, decision_id=other_alternative.id, now=NOW)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_override.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.override'`

- [ ] **Step 3: Implement**

Create `src/dispatch/live/override.py`:

```python
"""A human overriding a live assignment. Unlike shadow/overrides.py's CSV
import (a best-effort batch job that skips bad rows), this is a single
authenticated write from the dispatcher UI — a decision that doesn't belong
to the caller's organization/run/load, or isn't feasible, must raise, not be
silently dropped."""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dispatch.db.models.assignments import Assignment
from dispatch.db.models.audit import DispatchDecision
from dispatch.db.models.enums import AssignmentState


class OverrideValidationError(Exception):
    pass


def override_assignment(
    session: Session,
    organization_id: int,
    user_id: str,
    run_id: int,
    load_id: int,
    decision_id: int,
    now: datetime,
    reason: str | None = None,
) -> Assignment:
    decision = session.get(DispatchDecision, decision_id)
    if (
        decision is None
        or decision.organization_id != organization_id
        or decision.run_id != run_id
        or decision.load_id != load_id
    ):
        raise OverrideValidationError(
            f"decision {decision_id} does not belong to organization {organization_id}, run {run_id}, load {load_id}"
        )
    if not decision.feasible:
        raise OverrideValidationError(f"decision {decision_id} is not feasible, cannot override to it")

    current = session.scalars(
        select(Assignment).where(
            Assignment.organization_id == organization_id,
            Assignment.load_id == load_id,
            Assignment.state == AssignmentState.COMMITTED,
        )
    ).one_or_none()
    if current is not None:
        current.state = AssignmentState.SUPERSEDED

    new_assignment = Assignment(
        organization_id=organization_id,
        load_id=load_id,
        power_unit_id=decision.power_unit_id,
        state=AssignmentState.COMMITTED,
        planned_cost_cents=decision.cost_cents,
        created_by=f"DISPATCHER:{user_id}",
        created_at=now,
        committed_at=now,
        override_reason=reason,
    )
    session.add(new_assignment)
    session.commit()
    return new_assignment
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_override.py -v`
Expected: PASS, all five tests.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/live/override.py tests/live/test_override.py
git commit -m "feat: add dispatch.live.override for human override writes"
```

---

## Task 9: `dispatch/live/sweep.py` — backlog sweep

**Files:**
- Create: `src/dispatch/live/sweep.py`
- Test: `tests/live/test_sweep.py`

**Interfaces:**
- Consumes: `run_live_cycle` (Task 6).
- Produces: `run_backlog_sweep(session_factory, route_provider, now, weights=None) -> list[LiveCycleResult]` — re-runs the live cycle only for organizations that currently have at least one `Load` with `status=NEW`. Used by Task 11 (`api/dispatch_sweep.py`).

- [ ] **Step 1: Write the failing test**

Create `tests/live/test_sweep.py`:

```python
"""dispatch.live.sweep — the backlog sweep, closing the driver-availability
gap (see the spec's Architecture section: availability isn't a real DB
event, so this re-runs the live cycle only for organizations still sitting
on an uncovered load).

_make_load/_make_power_unit are duplicated here rather than imported from
tests/live/test_commit.py — see test_agent.py's identical note (Task 6):
`tests/` has no top-level __init__.py, so that cross-file import doesn't
resolve under pytest's default rootdir-relative collection."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from dispatch.db.models.assets import Driver, Facility, PowerUnit, Tractor, Trailer
from dispatch.db.models.enums import (
    AppointmentType, DriverPayType, DriverStatus, DutyStatus, EquipmentType,
    LoadStatus, SleeperSplitState, StopType, TriggerReason,
)
from dispatch.db.models.hos import HosClock
from dispatch.db.models.loads import Load, LoadRequirement, Stop
from dispatch.live.sweep import run_backlog_sweep
from dispatch.routing.stub import StubRouteProvider

NOW = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def _make_power_unit(session, organization_id):
    driver = Driver(
        organization_id=organization_id, cdl_number=f"CDL-{id(object())}", domicile_lat=44.9, domicile_lon=-93.2,
        pay_type=DriverPayType.PER_MILE, pay_rate_cents=60, target_weekly_miles=2500, status=DriverStatus.ACTIVE,
    )
    tractor = Tractor(organization_id=organization_id, unit_number=f"T-{id(object())}", cost_per_mile_cents=65)
    trailer = Trailer(organization_id=organization_id, unit_number=f"R-{id(object())}", equipment_type=EquipmentType.DRY_VAN, length_ft=53, max_weight_lb=44000, current_lat=44.9, current_lon=-93.2)
    session.add_all([driver, tractor, trailer])
    session.flush()
    unit = PowerUnit(organization_id=organization_id, tractor_id=tractor.id, trailer_id=trailer.id, driver_ids=[driver.id], effective_from=NOW - timedelta(days=30))
    session.add(unit)
    session.flush()
    session.add(HosClock(
        organization_id=organization_id, driver_id=driver.id, drive_seconds_remaining=11 * 3600,
        window_seconds_remaining=14 * 3600, seconds_until_break_required=8 * 3600, cycle_seconds_remaining=70 * 3600,
        sleeper_split_state=SleeperSplitState.NONE, current_duty_status=DutyStatus.OFF, as_of=NOW,
    ))
    session.commit()
    return unit, driver


def _make_load(session, organization_id, status=LoadStatus.NEW):
    facility = Facility(organization_id=organization_id, name="Test", lat=44.9, lon=-93.2)
    session.add(facility)
    session.flush()
    load = Load(organization_id=organization_id, reference_number=f"L-{id(object())}", status=status, revenue_cents=150_000, created_at=NOW)
    session.add(load)
    session.flush()
    session.add(LoadRequirement(organization_id=organization_id, load_id=load.id, equipment_type=EquipmentType.DRY_VAN, min_length_ft=53, max_weight_lb=44000, required_endorsements=[], team_required=False))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=1, stop_type=StopType.PICKUP, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=1), window_end=NOW + timedelta(hours=3), service_time_minutes=60, weight_lb=10000))
    session.add(Stop(organization_id=organization_id, load_id=load.id, sequence=2, stop_type=StopType.DELIVERY, facility_id=facility.id, lat=44.9, lon=-93.2, appointment_type=AppointmentType.FCFS, window_start=NOW + timedelta(hours=5), window_end=NOW + timedelta(hours=7), service_time_minutes=60, weight_lb=10000))
    session.commit()
    return load


def test_run_backlog_sweep_only_touches_organizations_with_an_uncovered_load(sqlite_session_factory, make_organization_via_factory):
    org_with_backlog = make_organization_via_factory("Has Backlog")
    org_fully_covered = make_organization_via_factory("Fully Covered")

    with sqlite_session_factory() as session:
        _make_load(session, org_with_backlog)  # no power unit seeded -> stays uncovered
        unit, driver = _make_power_unit(session, org_fully_covered)
        driver.email = "driver@example.com"
        session.commit()

    with patch("dispatch.live.sweep.run_live_cycle", wraps=lambda *a, **k: None) as mock_run:
        mock_run.return_value = None
        run_backlog_sweep(sqlite_session_factory, StubRouteProvider(), now=NOW)

    called_org_ids = [call.args[1] for call in mock_run.call_args_list]
    assert called_org_ids == [org_with_backlog]


def test_run_backlog_sweep_uses_backlog_sweep_trigger_reason(sqlite_session_factory, make_organization_via_factory):
    org_with_backlog = make_organization_via_factory("Has Backlog")
    with sqlite_session_factory() as session:
        _make_load(session, org_with_backlog)

    with patch("dispatch.live.sweep.run_live_cycle") as mock_run:
        run_backlog_sweep(sqlite_session_factory, StubRouteProvider(), now=NOW)

    assert mock_run.call_args.kwargs["trigger_reason"] == TriggerReason.BACKLOG_SWEEP


def test_run_backlog_sweep_continues_past_one_organizations_failure(sqlite_session_factory, make_organization_via_factory):
    org_a = make_organization_via_factory("Org A")
    org_b = make_organization_via_factory("Org B")
    with sqlite_session_factory() as session:
        _make_load(session, org_a)
        _make_load(session, org_b)

    with patch("dispatch.live.sweep.run_live_cycle", side_effect=[Exception("boom"), None]) as mock_run:
        run_backlog_sweep(sqlite_session_factory, StubRouteProvider(), now=NOW)

    assert mock_run.call_count == 2
```

This test needs two new fixtures that don't exist yet — a `sqlite_session_factory` (a `sessionmaker` bound to the same in-memory engine, since `run_backlog_sweep` opens its own session per organization like `shadow/runner.py` does) and `make_organization_via_factory`. Add them to `tests/conftest.py`:

```python
@pytest.fixture()
def sqlite_session_factory():
    """Like sqlite_session, but yields a session_factory (sessionmaker) instead
    of one open session — for code under test that opens its own session per
    organization, mirroring shadow/runner.py's pattern."""
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, (ARRAY, JSONB)):
                column.type = JSON()
            elif isinstance(column.type, DateTime) and column.type.timezone:
                column.type = _UTCDateTime()

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, future=True)


@pytest.fixture()
def make_organization_via_factory(sqlite_session_factory):
    def _make(name: str) -> int:
        with sqlite_session_factory() as session:
            org = Organization(name=name, created_at=datetime.now(timezone.utc))
            session.add(org)
            session.commit()
            return org.id
    return _make
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_sweep.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.sweep'`

- [ ] **Step 3: Implement**

Create `src/dispatch/live/sweep.py`:

```python
"""The backlog sweep: re-runs the live cycle for any organization that still
has an uncovered load, on a schedule (api/dispatch_sweep.py's Vercel Cron).
This is the fallback for the one thing that isn't a real DB event — driver
availability, computed live from HOS clocks, not a column change (see the
spec's Architecture section). Mirrors shadow/runner.py's one-session-per-org,
catch-and-continue shape."""
from datetime import datetime

from sqlalchemy import select

from dispatch.cost.config import CostWeights
from dispatch.db.models.enums import LoadStatus, TriggerReason
from dispatch.db.models.loads import Load
from dispatch.live.agent import LiveCycleResult, run_live_cycle
from dispatch.routing.provider import RouteProvider


def run_backlog_sweep(
    session_factory, route_provider: RouteProvider, now: datetime, weights: CostWeights | None = None
) -> list[LiveCycleResult]:
    with session_factory() as session:
        organization_ids = session.scalars(
            select(Load.organization_id).distinct().where(Load.status == LoadStatus.NEW)
        ).all()

    results: list[LiveCycleResult] = []
    for organization_id in organization_ids:
        with session_factory() as session:
            try:
                result = run_live_cycle(
                    session, organization_id, route_provider, now=now,
                    trigger_reason=TriggerReason.BACKLOG_SWEEP, weights=weights,
                )
            except Exception as exc:  # noqa: BLE001 — one tenant's failure must not stop the others
                print(f"[{now.isoformat()}] backlog sweep for organization {organization_id} FAILED: {exc}")
                continue
            results.append(result)
    return results
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_sweep.py -v`
Expected: PASS, all three tests.

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/live/sweep.py tests/live/test_sweep.py tests/conftest.py
git commit -m "feat: add dispatch.live.sweep, the backlog-sweep for driver-availability"
```

---

## Task 10: `api/dispatch_agent.py` — the new-load webhook Vercel Function

**Files:**
- Create: `api/dispatch_agent.py`
- Create: `api/requirements.txt`
- Create: `vercel.json`
- Test: `tests/api/test_dispatch_agent.py`
- Test: `tests/api/__init__.py`

**Interfaces:**
- Consumes: `run_live_cycle` (Task 6), `dispatch.db.base.SessionLocal`, `dispatch.routing.provider` (needs a real, non-stub `RouteProvider` — see Step 3's note).
- Produces: a Flask `app` object exposing `POST /api/dispatch_agent` — the Supabase webhook target (wired up in Task 14).

This is a **separate Vercel project from the Next.js app** (Task 15), deployed from the repository root, not from `web/`. Rationale: Vercel's Python builder installs from a `requirements.txt` in the build context; since `src/dispatch` and `pyproject.toml` live at the repo root, keeping these functions' project root at the repo root (with an `-e .` install) is simple and low-risk. Bundling them inside the Next.js app under `web/api/*.py` would require `src/dispatch` to be reachable from inside `web/`'s build context, which it isn't without either restructuring the repo or duplicating the package — not worth the complexity for three small functions. Two Vercel projects, each zero-config for its own framework, is the standard way to combine a Python service and a Next.js frontend that don't share a build. Confirm this against current Vercel docs (via the `vercel:vercel-functions` skill, if available) before the first real deploy — Vercel's exact Python runtime conventions are the one part of this plan not verified against a live deployment.

- [ ] **Step 1: Write the failing test**

Create `tests/api/__init__.py` (empty). Create `tests/api/test_dispatch_agent.py`:

```python
"""api/dispatch_agent.py — the Supabase Database Webhook target for a new
load. Tests the Flask app directly via its test client; run_live_cycle
itself is mocked, since it's already covered by tests/live/test_agent.py."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

from dispatch_agent import app  # noqa: E402


def test_dispatch_agent_calls_run_live_cycle_with_the_payloads_organization_id():
    with patch("dispatch_agent.SessionLocal") as mock_session_local, patch("dispatch_agent.run_live_cycle") as mock_run:
        mock_session = mock_session_local.return_value.__enter__.return_value
        mock_run.return_value.committed_assignments = []
        mock_run.return_value.uncovered_load_ids = []

        client = app.test_client()
        response = client.post("/api/dispatch_agent", json={"record": {"organization_id": 42, "id": 7}})

    assert response.status_code == 200
    assert mock_run.call_args.args[1] == 42


def test_dispatch_agent_returns_400_for_a_payload_missing_organization_id():
    client = app.test_client()
    response = client.post("/api/dispatch_agent", json={"record": {"id": 7}})
    assert response.status_code == 400
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/api/test_dispatch_agent.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch_agent'`

- [ ] **Step 3: Implement**

Create `api/requirements.txt`:

```
-e .
flask>=3.0
```

(`-e .` installs the `dispatch` package from the repo root's `pyproject.toml`, pulling in `resend`, `sqlalchemy`, `psycopg`, etc. transitively — see Task 3.)

Create `api/dispatch_agent.py`:

```python
"""Supabase Database Webhook target for a new-load INSERT (Task 14 wires up
the Postgres trigger + webhook that calls this). Runs one live dispatch
cycle for the load's organization. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.

NOTE: uses a real RouteProvider (not dispatch.routing.stub.StubRouteProvider,
which is test-only) — wire up whichever real provider the project has
configured for production routing before deploying (see README's "Swapping
providers later" section).
"""
from datetime import datetime, timezone

from flask import Flask, jsonify, request

from dispatch.db.base import SessionLocal
from dispatch.db.models.enums import TriggerReason
from dispatch.live.agent import run_live_cycle
from dispatch.routing.stub import StubRouteProvider  # TODO: swap for the real provider before production deploy

app = Flask(__name__)


@app.post("/api/dispatch_agent")
def handle_new_load():
    payload = request.get_json(silent=True) or {}
    record = payload.get("record") or {}
    organization_id = record.get("organization_id")
    if organization_id is None:
        return jsonify({"error": "payload.record.organization_id is required"}), 400

    with SessionLocal() as session:
        result = run_live_cycle(
            session, organization_id, StubRouteProvider(), now=datetime.now(timezone.utc),
            trigger_reason=TriggerReason.NEW_LOAD,
        )

    return jsonify({
        "run_id": result.run_id,
        "committed": len(result.committed_assignments),
        "uncovered": len(result.uncovered_load_ids),
    }), 200
```

Create `vercel.json`:

```json
{
  "functions": {
    "api/dispatch_agent.py": { "runtime": "@vercel/python" },
    "api/dispatch_sweep.py": { "runtime": "@vercel/python" },
    "api/dispatch_override.py": { "runtime": "@vercel/python" }
  }
}
```

(`dispatch_sweep.py` and `dispatch_override.py` are created in Tasks 11 and 12 — this file is written once now and extended by those tasks' cron/env config, not recreated.)

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/api/test_dispatch_agent.py -v`
Expected: PASS, both tests.

- [ ] **Step 5: Commit**

```bash
git add api/dispatch_agent.py api/requirements.txt vercel.json tests/api/__init__.py tests/api/test_dispatch_agent.py
git commit -m "feat: add api/dispatch_agent.py, the new-load webhook Vercel Function"
```

---

## Task 11: `api/dispatch_sweep.py` — the backlog-sweep Vercel Cron Function

**Files:**
- Create: `api/dispatch_sweep.py`
- Modify: `vercel.json`
- Test: `tests/api/test_dispatch_sweep.py`

**Interfaces:**
- Consumes: `run_backlog_sweep` (Task 9), `SessionLocal` (existing).
- Produces: a Flask `app` exposing `GET /api/dispatch_sweep` — Vercel Cron's target.

- [ ] **Step 1: Write the failing test**

Create `tests/api/test_dispatch_sweep.py`:

```python
"""api/dispatch_sweep.py — the Vercel Cron target for the backlog sweep."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

from dispatch_sweep import app  # noqa: E402


def test_dispatch_sweep_calls_run_backlog_sweep():
    with patch("dispatch_sweep.run_backlog_sweep") as mock_sweep:
        mock_sweep.return_value = []
        client = app.test_client()
        response = client.get("/api/dispatch_sweep")

    assert response.status_code == 200
    mock_sweep.assert_called_once()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/api/test_dispatch_sweep.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch_sweep'`

- [ ] **Step 3: Implement**

Create `api/dispatch_sweep.py`:

```python
"""Vercel Cron target for the backlog sweep (Task 9's run_backlog_sweep) —
see vercel.json's "crons" section for the schedule. GET, not POST: Vercel
Cron always issues a GET request."""
from datetime import datetime, timezone

from flask import Flask, jsonify

from dispatch.db.base import SessionLocal
from dispatch.live.sweep import run_backlog_sweep
from dispatch.routing.stub import StubRouteProvider  # TODO: swap for the real provider before production deploy

app = Flask(__name__)


@app.get("/api/dispatch_sweep")
def handle_sweep():
    results = run_backlog_sweep(SessionLocal, StubRouteProvider(), now=datetime.now(timezone.utc))
    return jsonify({"organizations_swept": len(results)}), 200
```

Edit `vercel.json`, add a `crons` section (every 5 minutes — adjust once real usage data suggests a better interval):

```json
{
  "functions": {
    "api/dispatch_agent.py": { "runtime": "@vercel/python" },
    "api/dispatch_sweep.py": { "runtime": "@vercel/python" },
    "api/dispatch_override.py": { "runtime": "@vercel/python" }
  },
  "crons": [
    { "path": "/api/dispatch_sweep", "schedule": "*/5 * * * *" }
  ]
}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/api/test_dispatch_sweep.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add api/dispatch_sweep.py vercel.json tests/api/test_dispatch_sweep.py
git commit -m "feat: add api/dispatch_sweep.py, the backlog-sweep Vercel Cron Function"
```

---

## Task 12: `profiles` table + Supabase RLS policies

**Files:**
- Create: `supabase/sql/002_profiles_and_rls.sql`

This is deliberately **not** an Alembic migration or a `dispatch.db.models` ORM class. `profiles.id` references Supabase's `auth.users` table, which only exists in a real Supabase project — not in the `sqlite_session` test fixture, and not something the core `dispatch` package (portable, Postgres-only, no Supabase-specific dependency) should know about. RLS policies reference `auth.uid()`, a Supabase/Postgres function, for the same reason. This file is applied via the Supabase SQL editor or `supabase db push` (Supabase CLI), documented, not run by `alembic upgrade head` or covered by the `pytest` suite.

**Interfaces:**
- Produces: `public.profiles(id UUID PK REFERENCES auth.users(id), organization_id BIGINT REFERENCES organizations(id), created_at TIMESTAMPTZ)`. RLS `SELECT` policies scoped to `profiles.organization_id` on `assignments`, `dispatch_decisions`, `dispatch_runs`, `loads`, `drivers`, `power_units`. Consumed by Task 13 (`dispatch/live/auth.py`'s organization lookup) and Task 17 (Next.js dashboard's direct Supabase reads).

- [ ] **Step 1: Write the SQL script**

Create `supabase/sql/002_profiles_and_rls.sql`:

```sql
-- Run via the Supabase SQL editor or `supabase db push` against your
-- project, AFTER `alembic upgrade head` has created organizations/drivers/
-- etc. Not an Alembic migration: profiles.id references auth.users, a
-- Supabase-managed table the core `dispatch` package has no business
-- knowing about (see this file's plan task for the full rationale).

create table public.profiles (
    id uuid primary key references auth.users(id) on delete cascade,
    organization_id bigint not null references public.organizations(id),
    created_at timestamptz not null default now()
);

alter table public.profiles enable row level security;

-- A user can read their own profile row (needed so the Next.js app can
-- resolve its own organization_id after login).
create policy "profiles_select_own"
    on public.profiles for select
    using (id = auth.uid());

-- Every tenant-owned table the dispatcher UI reads from directly (writes
-- all go through the Vercel Python Functions under api/, which use the
-- service-role key and bypass RLS — see Task 10-12's rationale) gets one
-- SELECT policy: only rows whose organization_id matches the caller's own
-- profiles.organization_id.
alter table public.assignments enable row level security;
create policy "assignments_select_own_org"
    on public.assignments for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.dispatch_decisions enable row level security;
create policy "dispatch_decisions_select_own_org"
    on public.dispatch_decisions for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.dispatch_runs enable row level security;
create policy "dispatch_runs_select_own_org"
    on public.dispatch_runs for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.loads enable row level security;
create policy "loads_select_own_org"
    on public.loads for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.drivers enable row level security;
create policy "drivers_select_own_org"
    on public.drivers for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));

alter table public.power_units enable row level security;
create policy "power_units_select_own_org"
    on public.power_units for select
    using (organization_id = (select organization_id from public.profiles where id = auth.uid()));
```

- [ ] **Step 2: Document how to apply it**

Add a short section to `README.md` under a new `## Dispatcher UI` heading (create the heading if `README.md` doesn't already have one that fits; otherwise append under the existing structure):

```markdown
## Dispatcher UI

After `alembic upgrade head`, apply the Supabase-specific profiles/RLS
script once per environment (not covered by Alembic — see
`supabase/sql/002_profiles_and_rls.sql`'s header comment for why):

```bash
psql "$DATABASE_URL" -f supabase/sql/002_profiles_and_rls.sql
```

New users need a `profiles` row created (linking their Supabase Auth user
id to an `organization_id`) before they can see any data — there's no
self-service signup in v1 (see the spec's non-goals); insert this manually
for now:

```sql
insert into public.profiles (id, organization_id) values ('<auth-user-uuid>', <organization_id>);
```
```

- [ ] **Step 3: Commit**

```bash
git add supabase/sql/002_profiles_and_rls.sql README.md
git commit -m "feat: add profiles table and RLS read policies for the dispatcher UI"
```

---

## Task 13: `dispatch/live/auth.py` + `api/dispatch_override.py`

**Files:**
- Create: `src/dispatch/live/auth.py`
- Create: `api/dispatch_override.py`
- Test: `tests/live/test_auth.py`
- Test: `tests/api/test_dispatch_override.py`

**Interfaces:**
- Consumes: `settings.supabase_jwt_secret` (Task 3), `override_assignment` (Task 8).
- Produces: `verify_supabase_jwt(token: str) -> str` — returns the verified user id (the JWT's `sub` claim), raises `jwt.InvalidTokenError` (or a subclass) if invalid/expired. `resolve_organization_id(session, user_id) -> int | None` — raw-SQL lookup against `profiles` (not ORM-mapped, per Task 12). A Flask `app` exposing `POST /api/dispatch_override` that the Next.js override panel (Task 18) calls.

- [ ] **Step 1: Write the failing test for `dispatch/live/auth.py`**

Create `tests/live/test_auth.py`:

```python
"""dispatch.live.auth — verifying a Supabase Auth JWT and resolving its
organization_id via the profiles table (Task 12's raw-SQL table, not an
ORM model — see that task for why)."""
from unittest.mock import patch

import jwt
import pytest

from dispatch.live.auth import resolve_organization_id, verify_supabase_jwt


def test_verify_supabase_jwt_returns_the_sub_claim_for_a_valid_token():
    with patch("dispatch.live.auth.settings") as mock_settings:
        mock_settings.supabase_jwt_secret = "test-secret"
        token = jwt.encode({"sub": "user-123", "aud": "authenticated"}, "test-secret", algorithm="HS256")

        user_id = verify_supabase_jwt(token)

    assert user_id == "user-123"


def test_verify_supabase_jwt_raises_for_a_token_signed_with_the_wrong_secret():
    with patch("dispatch.live.auth.settings") as mock_settings:
        mock_settings.supabase_jwt_secret = "test-secret"
        token = jwt.encode({"sub": "user-123", "aud": "authenticated"}, "wrong-secret", algorithm="HS256")

        with pytest.raises(jwt.InvalidTokenError):
            verify_supabase_jwt(token)


def test_resolve_organization_id_queries_the_profiles_table(sqlite_session, org_id):
    from sqlalchemy import text
    sqlite_session.execute(text(
        "CREATE TABLE profiles (id TEXT PRIMARY KEY, organization_id INTEGER NOT NULL)"
    ))
    sqlite_session.execute(
        text("INSERT INTO profiles (id, organization_id) VALUES (:id, :org_id)"),
        {"id": "user-123", "org_id": org_id},
    )
    sqlite_session.commit()

    assert resolve_organization_id(sqlite_session, "user-123") == org_id


def test_resolve_organization_id_returns_none_for_an_unknown_user(sqlite_session, org_id):
    from sqlalchemy import text
    sqlite_session.execute(text(
        "CREATE TABLE profiles (id TEXT PRIMARY KEY, organization_id INTEGER NOT NULL)"
    ))
    sqlite_session.commit()

    assert resolve_organization_id(sqlite_session, "unknown-user") is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/live/test_auth.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch.live.auth'`

- [ ] **Step 3: Implement `dispatch/live/auth.py`**

```python
"""Verifying the Supabase Auth JWT a Next.js Server Action forwards to
api/dispatch_override.py, and resolving the caller's organization_id.
profiles is Task 12's raw SQL table, not an ORM model (see that task) —
queried here with SQLAlchemy Core text(), not the ORM."""
import jwt
from sqlalchemy import text
from sqlalchemy.orm import Session

from dispatch.config import settings


def verify_supabase_jwt(token: str) -> str:
    """Returns the verified token's `sub` claim (the Supabase Auth user id).
    Raises jwt.InvalidTokenError (or a subclass) if the token is invalid,
    expired, or signed with the wrong secret."""
    payload = jwt.decode(token, settings.supabase_jwt_secret, algorithms=["HS256"], audience="authenticated")
    return payload["sub"]


def resolve_organization_id(session: Session, user_id: str) -> int | None:
    row = session.execute(
        text("SELECT organization_id FROM profiles WHERE id = :user_id"), {"user_id": user_id}
    ).one_or_none()
    return row[0] if row is not None else None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/live/test_auth.py -v`
Expected: PASS, all four tests.

- [ ] **Step 5: Write the failing test for `api/dispatch_override.py`**

Create `tests/api/test_dispatch_override.py`:

```python
"""api/dispatch_override.py — the Vercel Function the Next.js override panel
calls. Verifies the caller's Supabase JWT, resolves their organization_id,
and calls dispatch.live.override.override_assignment."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

from dispatch_override import app  # noqa: E402


def test_dispatch_override_rejects_a_missing_authorization_header():
    client = app.test_client()
    response = client.post("/api/dispatch_override", json={"run_id": 1, "load_id": 1, "decision_id": 1})
    assert response.status_code == 401


def test_dispatch_override_rejects_an_invalid_token():
    with patch("dispatch_override.verify_supabase_jwt", side_effect=Exception("bad token")):
        client = app.test_client()
        response = client.post(
            "/api/dispatch_override",
            json={"run_id": 1, "load_id": 1, "decision_id": 1},
            headers={"Authorization": "Bearer bad-token"},
        )
    assert response.status_code == 401


def test_dispatch_override_rejects_a_user_with_no_profile():
    with patch("dispatch_override.verify_supabase_jwt", return_value="user-123"), \
         patch("dispatch_override.SessionLocal") as mock_session_local, \
         patch("dispatch_override.resolve_organization_id", return_value=None):
        client = app.test_client()
        response = client.post(
            "/api/dispatch_override",
            json={"run_id": 1, "load_id": 1, "decision_id": 1},
            headers={"Authorization": "Bearer good-token"},
        )
    assert response.status_code == 403


def test_dispatch_override_calls_override_assignment_on_success():
    with patch("dispatch_override.verify_supabase_jwt", return_value="user-123"), \
         patch("dispatch_override.SessionLocal") as mock_session_local, \
         patch("dispatch_override.resolve_organization_id", return_value=42), \
         patch("dispatch_override.override_assignment") as mock_override:
        mock_override.return_value.id = 99
        client = app.test_client()
        response = client.post(
            "/api/dispatch_override",
            json={"run_id": 1, "load_id": 2, "decision_id": 3, "reason": "closer driver"},
            headers={"Authorization": "Bearer good-token"},
        )

    assert response.status_code == 200
    assert mock_override.call_args.kwargs["organization_id"] == 42
    assert mock_override.call_args.kwargs["user_id"] == "user-123"
    assert mock_override.call_args.kwargs["reason"] == "closer driver"
```

- [ ] **Step 6: Run test to verify it fails**

Run: `.venv/Scripts/pytest.exe tests/api/test_dispatch_override.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dispatch_override'`

- [ ] **Step 7: Implement `api/dispatch_override.py`**

```python
"""Vercel Function the Next.js override panel's Server Action calls (Task
18). This is the ONLY write path for overrides — the browser never writes
to Supabase directly for this, since validating an override (decision
belongs to this org/run/load, is feasible, supersede-then-commit as one
unit) is exactly the kind of multi-row transactional logic RLS alone can't
express safely. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.
"""
from datetime import datetime, timezone

from flask import Flask, jsonify, request

from dispatch.db.base import SessionLocal
from dispatch.live.auth import resolve_organization_id, verify_supabase_jwt
from dispatch.live.override import OverrideValidationError, override_assignment

app = Flask(__name__)


@app.post("/api/dispatch_override")
def handle_override():
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return jsonify({"error": "missing bearer token"}), 401

    token = auth_header.removeprefix("Bearer ")
    try:
        user_id = verify_supabase_jwt(token)
    except Exception:
        return jsonify({"error": "invalid token"}), 401

    payload = request.get_json(silent=True) or {}
    run_id, load_id, decision_id = payload.get("run_id"), payload.get("load_id"), payload.get("decision_id")
    reason = payload.get("reason")
    if run_id is None or load_id is None or decision_id is None:
        return jsonify({"error": "run_id, load_id, and decision_id are required"}), 400

    with SessionLocal() as session:
        organization_id = resolve_organization_id(session, user_id)
        if organization_id is None:
            return jsonify({"error": "no organization for this user"}), 403

        try:
            new_assignment = override_assignment(
                session, organization_id=organization_id, user_id=user_id, run_id=run_id, load_id=load_id,
                decision_id=decision_id, now=datetime.now(timezone.utc), reason=reason,
            )
        except OverrideValidationError as exc:
            return jsonify({"error": str(exc)}), 422

    return jsonify({"assignment_id": new_assignment.id}), 200
```

- [ ] **Step 8: Run test to verify it passes**

Run: `.venv/Scripts/pytest.exe tests/api/test_dispatch_override.py -v`
Expected: PASS, all four tests.

- [ ] **Step 9: Commit**

```bash
git add src/dispatch/live/auth.py api/dispatch_override.py tests/live/test_auth.py tests/api/test_dispatch_override.py
git commit -m "feat: add JWT verification and api/dispatch_override.py, the override write endpoint"
```

---

## Task 14: Supabase Postgres trigger + Database Webhook (new-load event)

**Files:**
- Create: `supabase/sql/003_new_load_webhook_trigger.sql`

**Interfaces:**
- Produces: a Postgres trigger on `public.loads` that fires `pg_net.http_post` to `api/dispatch_agent.py`'s deployed URL on every INSERT — this is what actually connects Task 10's function to real load data.

- [ ] **Step 1: Write the SQL script**

Create `supabase/sql/003_new_load_webhook_trigger.sql`:

```sql
-- Run via the Supabase SQL editor after api/dispatch_agent.py (Task 10) is
-- deployed and you have its production URL. Requires the `pg_net` extension
-- (enabled by default on Supabase projects) for the async HTTP call from a
-- trigger. Replace <DISPATCH_AGENT_URL> below with the real deployed URL,
-- e.g. https://<your-python-project>.vercel.app/api/dispatch_agent — this
-- is a per-environment value, not something to hardcode in this repo.

create extension if not exists pg_net;

create or replace function public.notify_dispatch_agent_of_new_load()
returns trigger
language plpgsql
security definer
as $$
begin
  perform net.http_post(
    url := '<DISPATCH_AGENT_URL>',
    body := jsonb_build_object('record', jsonb_build_object('id', new.id, 'organization_id', new.organization_id)),
    headers := jsonb_build_object('Content-Type', 'application/json')
  );
  return new;
end;
$$;

create trigger on_new_load_notify_dispatch_agent
  after insert on public.loads
  for each row
  execute function public.notify_dispatch_agent_of_new_load();
```

Note in the same file's header comment: alternatively, this can be configured through the Supabase dashboard's Database > Webhooks UI (Table: `loads`, Event: `Insert`, target: the same URL) instead of hand-written SQL — both produce the same underlying trigger; this script exists so the setup is reproducible/reviewable in version control rather than only living in dashboard clicks.

- [ ] **Step 2: Commit**

```bash
git add supabase/sql/003_new_load_webhook_trigger.sql
git commit -m "feat: add the new-load Postgres trigger + webhook SQL script"
```

---

## Task 15: Next.js app scaffold + Supabase client utilities

**Files:**
- Create: `web/package.json`
- Create: `web/tsconfig.json`
- Create: `web/next.config.mjs`
- Create: `web/app/layout.tsx`
- Create: `web/app/globals.css`
- Create: `web/lib/supabase/client.ts`
- Create: `web/lib/supabase/server.ts`
- Create: `web/.env.local.example`
- Create: `web/vercel.json`
- Create: `web/vitest.config.ts`
- Create: `web/vitest.setup.ts`

This is a **separate Vercel project from `api/`** (Task 10's rationale applies symmetrically) — Root Directory set to `web` when the project is created on Vercel.

**Interfaces:**
- Produces: `createBrowserClient()` (`lib/supabase/client.ts`) and `createServerClient()` (`lib/supabase/server.ts`) — the two Supabase client factories every later page/component uses.

- [ ] **Step 1: Create `web/package.json`**

```json
{
  "name": "dispatcher-ui",
  "version": "0.1.0",
  "private": true,
  "scripts": {
    "dev": "next dev",
    "build": "next build",
    "start": "next start",
    "lint": "next lint",
    "test": "vitest run"
  },
  "dependencies": {
    "next": "^15.0.0",
    "react": "^19.0.0",
    "react-dom": "^19.0.0",
    "@supabase/supabase-js": "^2.45.0",
    "@supabase/ssr": "^0.5.0"
  },
  "devDependencies": {
    "typescript": "^5.6.0",
    "@types/node": "^22.0.0",
    "@types/react": "^19.0.0",
    "@types/react-dom": "^19.0.0",
    "vitest": "^2.1.0",
    "@vitejs/plugin-react": "^4.3.0",
    "@testing-library/react": "^16.0.0",
    "@testing-library/jest-dom": "^6.5.0",
    "jsdom": "^25.0.0"
  }
}
```

- [ ] **Step 2: Create `web/tsconfig.json`**

```json
{
  "compilerOptions": {
    "target": "ES2017",
    "lib": ["dom", "dom.iterable", "esnext"],
    "allowJs": false,
    "skipLibCheck": true,
    "strict": true,
    "noEmit": true,
    "esModuleInterop": true,
    "module": "esnext",
    "moduleResolution": "bundler",
    "resolveJsonModule": true,
    "isolatedModules": true,
    "jsx": "preserve",
    "incremental": true,
    "paths": { "@/*": ["./*"] }
  },
  "include": ["next-env.d.ts", "**/*.ts", "**/*.tsx"],
  "exclude": ["node_modules"]
}
```

- [ ] **Step 3: Create `web/next.config.mjs`**

```js
/** @type {import('next').NextConfig} */
const nextConfig = {};
export default nextConfig;
```

- [ ] **Step 4: Create `web/app/globals.css`**

```css
:root {
  color-scheme: light dark;
}

body {
  margin: 0;
  font-family: system-ui, -apple-system, sans-serif;
}
```

- [ ] **Step 5: Create `web/app/layout.tsx`**

```tsx
import "./globals.css";

export const metadata = {
  title: "Dispatcher",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
```

- [ ] **Step 6: Create the Supabase client utilities**

Create `web/lib/supabase/client.ts` (browser-side, used by client components):

```ts
import { createBrowserClient } from "@supabase/ssr";

export function createClient() {
  return createBrowserClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!
  );
}
```

Create `web/lib/supabase/server.ts` (server components / Server Actions, reads the session from cookies):

```ts
import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";

export async function createClient() {
  const cookieStore = await cookies();
  return createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      cookies: {
        getAll: () => cookieStore.getAll(),
        setAll: (cookiesToSet) => {
          cookiesToSet.forEach(({ name, value, options }) => cookieStore.set(name, value, options));
        },
      },
    }
  );
}
```

- [ ] **Step 7: Create `web/.env.local.example`**

```
# From your Supabase project's Settings > API.
NEXT_PUBLIC_SUPABASE_URL=
NEXT_PUBLIC_SUPABASE_ANON_KEY=

# The deployed URL of the separate api/ Vercel project (Tasks 10-13).
NEXT_PUBLIC_DISPATCH_OVERRIDE_URL=
```

- [ ] **Step 8: Create `web/vercel.json`**

```json
{}
```

(Empty — Next.js needs no custom Vercel config beyond Root Directory being set to `web` when the project is created; this file exists so `web/` is unambiguously its own project root.)

- [ ] **Step 9: Create the Vitest config (component tests, Task 18 uses this)**

Create `web/vitest.config.ts`:

```ts
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    setupFiles: ["./vitest.setup.ts"],
  },
});
```

Create `web/vitest.setup.ts`:

```ts
import "@testing-library/jest-dom/vitest";
```

- [ ] **Step 10: Verify it builds**

Run: `cd web && npm install && npm run build`
Expected: build succeeds (a mostly-empty app with just the root layout).

- [ ] **Step 11: Commit**

```bash
git add web/
git commit -m "feat: scaffold the Next.js dispatcher UI app"
```

---

## Task 16: Login page + auth middleware

**Files:**
- Create: `web/middleware.ts`
- Create: `web/app/login/page.tsx`
- Create: `web/app/login/actions.ts`

**Interfaces:**
- Produces: unauthenticated requests to any route other than `/login` redirect to `/login`; a successful login redirects to `/dashboard` (Task 17).

- [ ] **Step 1: Create `web/middleware.ts`**

```ts
import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";

export async function middleware(request: NextRequest) {
  let response = NextResponse.next({ request });

  const supabase = createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      cookies: {
        getAll: () => request.cookies.getAll(),
        setAll: (cookiesToSet) => {
          cookiesToSet.forEach(({ name, value }) => request.cookies.set(name, value));
          response = NextResponse.next({ request });
          cookiesToSet.forEach(({ name, value, options }) => response.cookies.set(name, value, options));
        },
      },
    }
  );

  const { data: { user } } = await supabase.auth.getUser();

  if (!user && request.nextUrl.pathname !== "/login") {
    return NextResponse.redirect(new URL("/login", request.url));
  }

  return response;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
```

- [ ] **Step 2: Create `web/app/login/actions.ts`**

```ts
"use server";

import { redirect } from "next/navigation";
import { createClient } from "@/lib/supabase/server";

export async function login(formData: FormData) {
  const supabase = await createClient();
  const { error } = await supabase.auth.signInWithPassword({
    email: formData.get("email") as string,
    password: formData.get("password") as string,
  });

  if (error) {
    redirect(`/login?error=${encodeURIComponent(error.message)}`);
  }
  redirect("/dashboard");
}
```

- [ ] **Step 3: Create `web/app/login/page.tsx`**

```tsx
import { login } from "./actions";

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ error?: string }>;
}) {
  const { error } = await searchParams;

  return (
    <main style={{ maxWidth: 360, margin: "80px auto", padding: "0 16px" }}>
      <h1>Sign in</h1>
      {error && <p style={{ color: "crimson" }}>{error}</p>}
      <form action={login}>
        <label>
          Email
          <input name="email" type="email" required style={{ display: "block", width: "100%", marginBottom: 12 }} />
        </label>
        <label>
          Password
          <input name="password" type="password" required style={{ display: "block", width: "100%", marginBottom: 12 }} />
        </label>
        <button type="submit">Sign in</button>
      </form>
    </main>
  );
}
```

- [ ] **Step 4: Verify it builds**

Run: `cd web && npm run build`
Expected: build succeeds.

- [ ] **Step 5: Commit**

```bash
git add web/middleware.ts web/app/login/
git commit -m "feat: add Supabase Auth login page and route-guarding middleware"
```

---

## Task 17: Dashboard — split view (exceptions panel + live feed)

**Files:**
- Create: `web/app/dashboard/page.tsx`
- Create: `web/app/dashboard/ExceptionsPanel.tsx`
- Create: `web/app/dashboard/LiveFeed.tsx`
- Create: `web/lib/types.ts`

**Interfaces:**
- Consumes: `createClient` (server, Task 15) for the initial load; `createClient` (browser, Task 15) for the Realtime subscription.
- Produces: `/dashboard` — the split-view layout validated in brainstorming (always-visible exceptions panel + live feed below).

- [ ] **Step 1: Create `web/lib/types.ts`**

```ts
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
```

- [ ] **Step 2: Create `web/app/dashboard/page.tsx`** (server component: initial fetch)

```tsx
import { createClient } from "@/lib/supabase/server";
import { ExceptionsPanel } from "./ExceptionsPanel";
import { LiveFeed } from "./LiveFeed";

export default async function DashboardPage() {
  const supabase = await createClient();

  const [{ data: exceptions }, { data: decidedLoadIds }, { data: assignments }] = await Promise.all([
    supabase.from("loads").select("*").eq("status", "NEW").order("created_at", { ascending: false }),
    // Loads a run has actually considered (has >=1 dispatch_decisions row) —
    // a NEW load NOT in this set has never been evaluated at all, which
    // means the trigger/webhook/function chain likely failed for it (the
    // spec's "Function raises/times out before commit" error case), not
    // that the solver genuinely found no feasible driver. The panel tells
    // these apart (see ExceptionsPanel's `hasRun` prop) rather than showing
    // every NEW load identically.
    supabase.from("dispatch_decisions").select("load_id"),
    supabase
      .from("assignments")
      .select("*")
      .in("state", ["COMMITTED", "SUPERSEDED"])
      .order("committed_at", { ascending: false })
      .limit(50),
  ]);

  const evaluatedLoadIds = new Set((decidedLoadIds ?? []).map((row) => row.load_id));

  return (
    <main style={{ display: "grid", gridTemplateColumns: "320px 1fr", gap: 24, padding: 24 }}>
      <ExceptionsPanel
        initialExceptions={exceptions ?? []}
        initialEvaluatedLoadIds={Array.from(evaluatedLoadIds)}
      />
      <LiveFeed initialAssignments={assignments ?? []} />
    </main>
  );
}
```

- [ ] **Step 3: Create `web/app/dashboard/ExceptionsPanel.tsx`** (client component: Realtime-updated)

```tsx
"use client";

import { useEffect, useState } from "react";
import { createClient } from "@/lib/supabase/client";
import type { Load } from "@/lib/types";

const STALE_MINUTES = 10; // matches api/dispatch_sweep.py's 5-minute cron — two missed sweeps

export function ExceptionsPanel({
  initialExceptions,
  initialEvaluatedLoadIds,
}: {
  initialExceptions: Load[];
  initialEvaluatedLoadIds: number[];
}) {
  const [exceptions, setExceptions] = useState(initialExceptions);
  const [evaluatedLoadIds, setEvaluatedLoadIds] = useState(new Set(initialEvaluatedLoadIds));

  useEffect(() => {
    const supabase = createClient();
    const refetch = () => {
      Promise.all([
        supabase.from("loads").select("*").eq("status", "NEW").order("created_at", { ascending: false }),
        supabase.from("dispatch_decisions").select("load_id"),
      ]).then(([{ data: loads }, { data: decisions }]) => {
        setExceptions(loads ?? []);
        setEvaluatedLoadIds(new Set((decisions ?? []).map((row) => row.load_id)));
      });
    };

    const channel = supabase
      .channel("loads-exceptions")
      .on("postgres_changes", { event: "*", schema: "public", table: "loads" }, refetch)
      .on("postgres_changes", { event: "*", schema: "public", table: "dispatch_decisions" }, refetch)
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  return (
    <section style={{ border: "1px solid #e5484d", borderRadius: 8, padding: 16 }}>
      <h2>Needs you ({exceptions.length})</h2>
      {exceptions.length === 0 && <p>Nothing outstanding.</p>}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {exceptions.map((load) => {
          const neverEvaluated = !evaluatedLoadIds.has(load.id);
          const ageMinutes = (Date.now() - new Date(load.created_at).getTime()) / 60_000;
          const isStale = neverEvaluated && ageMinutes > STALE_MINUTES;
          return (
            <li key={load.id} style={{ padding: "8px 0", borderBottom: "1px solid #eee" }}>
              {load.reference_number}:{" "}
              {isStale
                ? "no dispatch run yet — may indicate a failed trigger, check api/dispatch_agent.py logs"
                : neverEvaluated
                ? "waiting for the next run"
                : "no feasible driver"}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
```

- [ ] **Step 4: Create `web/app/dashboard/LiveFeed.tsx`** (client component: Realtime-updated, includes the Override trigger)

```tsx
"use client";

import { useEffect, useState } from "react";
import { createClient } from "@/lib/supabase/client";
import type { Assignment } from "@/lib/types";

export function LiveFeed({ initialAssignments }: { initialAssignments: Assignment[] }) {
  const [assignments, setAssignments] = useState(initialAssignments);
  const [overridingLoadId, setOverridingLoadId] = useState<number | null>(null);

  useEffect(() => {
    const supabase = createClient();
    const channel = supabase
      .channel("assignments-feed")
      .on("postgres_changes", { event: "*", schema: "public", table: "assignments" }, () => {
        supabase
          .from("assignments")
          .select("*")
          .in("state", ["COMMITTED", "SUPERSEDED"])
          .order("committed_at", { ascending: false })
          .limit(50)
          .then(({ data }) => setAssignments(data ?? []));
      })
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  return (
    <section>
      <h2>Live feed</h2>
      <ul style={{ listStyle: "none", padding: 0 }}>
        {assignments.map((assignment) => (
          <li key={assignment.id} style={{ padding: "8px 0", borderBottom: "1px solid #eee" }}>
            Load {assignment.load_id} → power unit {assignment.power_unit_id} ({assignment.created_by})
            {assignment.state === "COMMITTED" && (
              <button onClick={() => setOverridingLoadId(assignment.load_id)} style={{ marginLeft: 12 }}>
                Override
              </button>
            )}
          </li>
        ))}
      </ul>
      {overridingLoadId !== null && (
        // OverridePanel is added in Task 18; imported lazily here to keep
        // this task's diff focused on the feed itself.
        <div id="override-panel-mount" data-load-id={overridingLoadId} />
      )}
    </section>
  );
}
```

(Task 18 replaces the `#override-panel-mount` placeholder div with the real `OverridePanel` import — flagged there, not left unresolved here, since Task 18 is the very next task and owns that component.)

- [ ] **Step 5: Verify it builds**

Run: `cd web && npm run build`
Expected: build succeeds.

- [ ] **Step 6: Commit**

```bash
git add web/app/dashboard/ web/lib/types.ts
git commit -m "feat: add the split-view dashboard (exceptions panel + live feed)"
```

---

## Task 18: Override side panel

**Files:**
- Create: `web/app/dashboard/OverridePanel.tsx`
- Create: `web/app/dashboard/OverridePanel.test.tsx`
- Modify: `web/app/dashboard/LiveFeed.tsx`

**Interfaces:**
- Consumes: `NEXT_PUBLIC_DISPATCH_OVERRIDE_URL` (Task 15's env var), the Supabase browser client (for the read-only ranked-alternatives query, RLS-scoped per Task 12), `vitest`/`@testing-library/react` (Task 15's dev dependencies).
- Produces: clicking "Override" opens a panel showing the agent's reasoning, ranked alternatives, and an optional reason field; confirming calls `api/dispatch_override.py` (Task 13).

- [ ] **Step 1: Create `web/app/dashboard/OverridePanel.tsx`**

```tsx
"use client";

import { useEffect, useState } from "react";
import { createClient } from "@/lib/supabase/client";

type DecisionRow = {
  id: number;
  run_id: number;
  power_unit_id: number;
  cost_cents: number;
  deadhead_miles: number | null;
};

export function OverridePanel({ loadId, onClose }: { loadId: number; onClose: () => void }) {
  const [chosen, setChosen] = useState<DecisionRow | null>(null);
  const [alternatives, setAlternatives] = useState<DecisionRow[]>([]);
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const supabase = createClient();
    supabase
      .from("dispatch_decisions")
      .select("id, run_id, power_unit_id, cost_cents, deadhead_miles, feasible, chosen")
      .eq("load_id", loadId)
      .then(({ data }) => {
        const rows = (data ?? []) as (DecisionRow & { feasible: boolean; chosen: boolean })[];
        setChosen(rows.find((r) => r.chosen) ?? null);
        setAlternatives(
          rows.filter((r) => r.feasible && !r.chosen).sort((a, b) => a.cost_cents - b.cost_cents)
        );
      });
  }, [loadId]);

  async function handleAssign(decision: DecisionRow) {
    setSubmitting(true);
    setError(null);
    const supabase = createClient();
    const { data: { session } } = await supabase.auth.getSession();

    const response = await fetch(process.env.NEXT_PUBLIC_DISPATCH_OVERRIDE_URL!, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${session?.access_token}`,
      },
      body: JSON.stringify({
        run_id: decision.run_id,
        load_id: loadId,
        decision_id: decision.id,
        reason: reason || undefined,
      }),
    });

    setSubmitting(false);
    if (!response.ok) {
      const body = await response.json();
      setError(body.error ?? "Override failed");
      return;
    }
    onClose();
  }

  return (
    <aside style={{ border: "1px solid #ccc", borderRadius: 8, padding: 16, marginTop: 16 }}>
      <button onClick={onClose} style={{ float: "right" }}>×</button>
      <h3>Override load {loadId}</h3>
      {chosen && (
        <p>
          Agent chose power unit {chosen.power_unit_id} — cost ${(chosen.cost_cents / 100).toFixed(2)}
          {chosen.deadhead_miles != null && `, ${chosen.deadhead_miles.toFixed(0)} empty miles`}
        </p>
      )}
      <h4>Other feasible drivers</h4>
      {alternatives.length === 0 && <p>No other feasible drivers for this run.</p>}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {alternatives.map((alt) => (
          <li key={alt.id} style={{ padding: "6px 0" }}>
            Power unit {alt.power_unit_id} — ${(alt.cost_cents / 100).toFixed(2)}
            <button onClick={() => handleAssign(alt)} disabled={submitting} style={{ marginLeft: 8 }}>
              Assign
            </button>
          </li>
        ))}
      </ul>
      <label style={{ display: "block", marginTop: 12 }}>
        Reason for override (optional)
        <input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          style={{ display: "block", width: "100%" }}
        />
      </label>
      {error && <p style={{ color: "crimson" }}>{error}</p>}
    </aside>
  );
}
```

- [ ] **Step 2: Wire it into `LiveFeed.tsx`**

Edit `web/app/dashboard/LiveFeed.tsx` — add the import and replace the placeholder mount div:

```tsx
import { OverridePanel } from "./OverridePanel";
```

```tsx
      {overridingLoadId !== null && (
        <OverridePanel loadId={overridingLoadId} onClose={() => setOverridingLoadId(null)} />
      )}
```

- [ ] **Step 3: Write the component test**

Per the spec's Testing strategy ("component-level tests for the override panel — correct alternatives shown, reason field optional, confirm writes the right shape"). Create `web/app/dashboard/OverridePanel.test.tsx`:

```tsx
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { OverridePanel } from "./OverridePanel";

const mockThen = vi.fn();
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
});
```

- [ ] **Step 4: Run the tests**

Run: `cd web && npm run test`
Expected: PASS, all four tests.

- [ ] **Step 5: Verify the build still succeeds**

Run: `cd web && npm run build`
Expected: build succeeds.

- [ ] **Step 6: Commit**

```bash
git add web/app/dashboard/OverridePanel.tsx web/app/dashboard/OverridePanel.test.tsx web/app/dashboard/LiveFeed.tsx web/package.json web/vitest.config.ts web/vitest.setup.ts
git commit -m "feat: add the override side panel with ranked alternatives, plus component tests"
```

---

## Task 19: Full-suite verification and documentation

**Files:**
- Modify: `docs/DECISIONS.md`
- Modify: `HANDOVER.md`
- Modify: `README.md`

**Interfaces:** None — this task is verification and documentation only, no new code.

- [ ] **Step 1: Run the full Python test suite**

Run: `.venv/Scripts/pytest.exe -q`
Expected: every existing test still passes, plus every test added in Tasks 1-13 (this plan adds roughly 30 new tests across `tests/live/`, `tests/api/`, and the modified `tests/test_models_roundtrip.py`/`tests/solver/test_cycle.py`/`tests/conftest.py`).

- [ ] **Step 2: Run the Next.js test suite and production build**

Run: `cd web && npm run test && npm run build`
Expected: the `OverridePanel` component tests (Task 18) pass, and the production build succeeds.

- [ ] **Step 3: Add a `docs/DECISIONS.md` section**

Following the exact pattern of every prior milestone's section (and the multi-tenancy pivot's), append a `## Dispatcher UI (live agent + override UI)` section summarizing: the TENTATIVE→COMMITTED→SUPERSEDED assignment lifecycle, why `assignments` was reused instead of new `dispatch_decisions` columns (the correction made during planning), the two-Vercel-project architecture, and the backlog-sweep design for the driver-availability gap. Cross-reference `docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md` and this plan file.

- [ ] **Step 4: Update `HANDOVER.md`**

Add a new top "UPDATE" section (following this file's own established pattern — see UPDATE 3) recording that the dispatcher UI sub-project is implemented, what manual steps remain before it's truly live (apply `supabase/sql/*.sql`, insert a `profiles` row for the first real user, deploy both Vercel projects with their env vars, wire the real `RouteProvider` in `api/dispatch_agent.py`/`api/dispatch_sweep.py` in place of `StubRouteProvider`, confirm the exact Vercel Python runtime convention against current docs), and what's still deferred per the spec's non-goals (full accounts/auth, driver portal, the other four SaaS sub-projects).

- [ ] **Step 5: Add manual verification steps to `README.md`**

Under the `## Dispatcher UI` heading added in Task 12, add a short "Manual verification" subsection: insert a real load against a real Supabase project, confirm the webhook fires `api/dispatch_agent.py`, confirm an email arrives, confirm the dashboard reflects the assignment live via Realtime — the equivalent of the shadow-mode gate demos every prior milestone got (per the spec's Testing strategy section).

- [ ] **Step 6: Commit**

```bash
git add docs/DECISIONS.md HANDOVER.md README.md
git commit -m "docs: record the dispatcher UI sub-project in DECISIONS.md and HANDOVER.md"
```
