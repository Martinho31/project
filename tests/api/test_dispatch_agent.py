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


def test_dispatch_agent_returns_400_for_a_non_dict_record():
    client = app.test_client()
    response = client.post("/api/dispatch_agent", json={"record": "not-a-dict"})
    assert response.status_code == 400
