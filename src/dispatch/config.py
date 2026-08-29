"""Central settings. Load once, import everywhere — never read os.environ elsewhere."""
from pydantic_settings import BaseSettings, SettingsConfigDict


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


settings = Settings()
