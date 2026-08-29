# Entity-Relationship Diagram

Matches architecture §8, with two additions: a `facilities` table (§8 references
`facility_id` from both `stops` and `facility_dwell_stats` but never defines the
table itself — see DECISIONS.md), and the `organizations` table added for the
multi-tenancy pivot (see DECISIONS.md's "Multi-tenancy" section and
`docs/superpowers/specs/2026-08-23-multi-tenancy-design.md`).

Every table below except `MARKET_VALUES` carries a required `organization_id`
FK into `ORGANIZATIONS` — `market_values` is deliberately global (KMA-based
market pricing is industry data, not carrier-specific). What were previously
globally-unique columns (`cdl_number`, `tractors.unit_number`,
`trailers.unit_number`, `loads.reference_number`) are now unique per
organization instead, annotated below.

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ DRIVERS : owns
    ORGANIZATIONS ||--o{ TRACTORS : owns
    ORGANIZATIONS ||--o{ TRAILERS : owns
    ORGANIZATIONS ||--o{ POWER_UNITS : owns
    ORGANIZATIONS ||--o{ FACILITIES : owns
    ORGANIZATIONS ||--o{ HOS_CLOCKS : owns
    ORGANIZATIONS ||--o{ LOADS : owns
    ORGANIZATIONS ||--o{ STOPS : owns
    ORGANIZATIONS ||--o{ LOAD_REQUIREMENTS : owns
    ORGANIZATIONS ||--o{ ASSIGNMENTS : owns
    ORGANIZATIONS ||--o{ ASSIGNMENT_STOPS : owns
    ORGANIZATIONS ||--o{ DISPATCH_RUNS : owns
    ORGANIZATIONS ||--o{ DISPATCH_DECISIONS : owns
    ORGANIZATIONS ||--o{ DISPATCHER_OVERRIDES : owns
    ORGANIZATIONS ||--o{ FACILITY_DWELL_STATS : owns
    ORGANIZATIONS ||--o{ POSITIONS : owns
    ORGANIZATIONS {
        int id PK
        string name "unique"
        datetime created_at
    }

    DRIVERS ||--o{ HOS_CLOCKS : "has current"
    DRIVERS {
        int id PK
        int organization_id FK
        string cdl_number "unique per organization"
        float domicile_lat
        float domicile_lon
        string pay_type
        int pay_rate_cents
        string_array endorsements
        datetime home_time_promised_by
        int target_weekly_miles
        string status
        string email "nullable"
    }

    TRACTORS {
        int id PK
        int organization_id FK
        string unit_number "unique per organization"
        string eld_device_id
        string vin
        int cost_per_mile_cents
        string status
    }

    TRAILERS }o--|| TRACTORS : "currently pulled by"
    TRAILERS {
        int id PK
        int organization_id FK
        string unit_number "unique per organization"
        string equipment_type
        int length_ft
        int max_weight_lb
        bool has_liftgate
        int temp_min_f
        int temp_max_f
        float current_lat
        float current_lon
        int current_tractor_id FK
        string status
    }

    POWER_UNITS }o--|| TRACTORS : uses
    POWER_UNITS }o--o| TRAILERS : uses
    POWER_UNITS {
        int id PK
        int organization_id FK
        int tractor_id FK
        int trailer_id FK
        bigint_array driver_ids "supports team ops"
        datetime effective_from
        datetime effective_to
    }

    HOS_CLOCKS {
        int driver_id PK_FK
        int organization_id FK "denormalized from drivers; queried directly and heavily"
        int drive_seconds_remaining
        int window_seconds_remaining
        int seconds_until_break_required
        int cycle_seconds_remaining
        string sleeper_split_state
        string current_duty_status
        datetime as_of
    }

    FACILITIES ||--o{ STOPS : "located at"
    FACILITIES ||--o{ FACILITY_DWELL_STATS : "dwell history for"
    FACILITIES {
        int id PK
        int organization_id FK
        string name
        float lat
        float lon
    }

    LOADS ||--o{ STOPS : "ordered sequence of"
    LOADS ||--|| LOAD_REQUIREMENTS : requires
    LOADS ||--o{ ASSIGNMENTS : "covered by"
    LOADS {
        int id PK
        int organization_id FK
        int customer_id
        string reference_number "unique per organization"
        string status
        int revenue_cents
        int purchased_transport_cost_cents "prices the uncovered-load option"
        datetime created_at
    }

    STOPS ||--o{ ASSIGNMENT_STOPS : "planned/actual times for"
    STOPS {
        int id PK
        int organization_id FK
        int load_id FK
        int sequence
        string stop_type
        int facility_id FK
        float lat
        float lon
        string appointment_type
        datetime window_start
        datetime window_end
        int service_time_minutes
        int weight_lb
        bool driver_load
    }

    LOAD_REQUIREMENTS {
        int load_id PK_FK
        int organization_id FK
        string equipment_type
        int min_length_ft
        int max_weight_lb
        string_array required_endorsements
        int temp_f
        bool team_required
    }

    ASSIGNMENTS }o--|| LOADS : covers
    ASSIGNMENTS }o--|| POWER_UNITS : assigns
    ASSIGNMENTS ||--o{ ASSIGNMENT_STOPS : "planned/actual per stop"
    ASSIGNMENTS {
        int id PK
        int organization_id FK
        int load_id FK
        int power_unit_id FK
        string state "TENTATIVE -> COMMITTED (live) -> SUPERSEDED (overridden)"
        int planned_cost_cents
        int actual_cost_cents
        string created_by
        datetime created_at
        datetime committed_at
        string override_reason "nullable"
    }

    ASSIGNMENT_STOPS {
        int assignment_id PK_FK
        int stop_id PK_FK
        int organization_id FK
        datetime planned_arrival
        datetime planned_departure
        datetime actual_arrival
        datetime actual_departure
    }

    DISPATCH_RUNS ||--o{ DISPATCH_DECISIONS : produces
    DISPATCH_RUNS ||--o{ DISPATCHER_OVERRIDES : "compared against"
    DISPATCH_RUNS {
        int id PK
        int organization_id FK
        datetime ran_at
        datetime horizon_end
        int n_units
        int n_loads
        int solver_ms
        int total_cost_cents
        string mode "SHADOW in MVP"
        string trigger_reason "NEW_LOAD or BACKLOG_SWEEP"
    }

    DISPATCH_DECISIONS }o--|| LOADS : considers
    DISPATCH_DECISIONS }o--|| POWER_UNITS : considers
    DISPATCH_DECISIONS {
        int id PK
        int organization_id FK
        int run_id FK
        int load_id FK
        int power_unit_id FK
        bool feasible
        string infeasibility_reason
        int cost_cents
        jsonb cost_breakdown
        bool chosen
        float deadhead_miles
        float loaded_miles
    }

    DISPATCHER_OVERRIDES }o--|| LOADS : "re-covers"
    DISPATCHER_OVERRIDES {
        int id PK
        int organization_id FK
        int run_id FK
        int load_id FK
        int solver_unit_id FK
        int human_unit_id FK
        string reason_code
        string notes
        datetime created_at
    }

    FACILITY_DWELL_STATS {
        int facility_id PK_FK
        int day_of_week PK
        int hour_bucket PK
        int organization_id FK
        int p50_minutes
        int p90_minutes
        int sample_size
    }

    MARKET_VALUES {
        string kma_code PK
        date as_of_date PK
        int value_index
        string source
    }

    POSITIONS }o--|| TRACTORS : tracks
    POSITIONS {
        int tractor_id PK_FK
        datetime recorded_at PK
        int organization_id FK
        float lat
        float lon
        float speed_mph
        float heading
        int odometer
    }
```

`MARKET_VALUES` intentionally has no relationship to `ORGANIZATIONS` — it is
the one table in the schema that stays global.
