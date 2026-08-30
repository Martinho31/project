"""api/dispatch_agent.py — the Supabase Database Webhook target for a new
load. Tests the Flask app directly via its test client; run_live_cycle
itself is mocked, since it's already covered by tests/live/test_agent.py."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

from dispatch_agent import app  # noqa: E402

AUTH_HEADERS = {"Authorization": "Bearer test-webhook-secret"}


def test_dispatch_agent_calls_run_live_cycle_with_the_payloads_organization_id():
    with patch("dispatch_agent.settings") as mock_settings, \
         patch("dispatch_agent.SessionLocal") as mock_session_local, \
         patch("dispatch_agent.run_live_cycle") as mock_run:
        mock_settings.dispatch_webhook_secret = "test-webhook-secret"
        mock_session = mock_session_local.return_value.__enter__.return_value
        mock_run.return_value.committed_assignments = []
        mock_run.return_value.uncovered_load_ids = []

        client = app.test_client()
        response = client.post(
            "/api/dispatch_agent", json={"record": {"organization_id": 42, "id": 7}}, headers=AUTH_HEADERS
        )

    assert response.status_code == 200
    assert mock_run.call_args.args[1] == 42


def test_dispatch_agent_returns_400_for_a_payload_missing_organization_id():
    with patch("dispatch_agent.settings") as mock_settings:
        mock_settings.dispatch_webhook_secret = "test-webhook-secret"
        client = app.test_client()
        response = client.post("/api/dispatch_agent", json={"record": {"id": 7}}, headers=AUTH_HEADERS)
    assert response.status_code == 400


def test_dispatch_agent_returns_400_for_a_non_dict_record():
    with patch("dispatch_agent.settings") as mock_settings:
        mock_settings.dispatch_webhook_secret = "test-webhook-secret"
        client = app.test_client()
        response = client.post("/api/dispatch_agent", json={"record": "not-a-dict"}, headers=AUTH_HEADERS)
    assert response.status_code == 400


def test_dispatch_agent_rejects_a_missing_authorization_header():
    with patch("dispatch_agent.settings") as mock_settings, patch("dispatch_agent.run_live_cycle") as mock_run:
        mock_settings.dispatch_webhook_secret = "test-webhook-secret"
        client = app.test_client()
        response = client.post("/api/dispatch_agent", json={"record": {"organization_id": 42}})

    assert response.status_code == 401
    mock_run.assert_not_called()


def test_dispatch_agent_rejects_a_wrong_bearer_token():
    with patch("dispatch_agent.settings") as mock_settings, patch("dispatch_agent.run_live_cycle") as mock_run:
        mock_settings.dispatch_webhook_secret = "test-webhook-secret"
        client = app.test_client()
        response = client.post(
            "/api/dispatch_agent",
            json={"record": {"organization_id": 42}},
            headers={"Authorization": "Bearer wrong-secret"},
        )

    assert response.status_code == 401
    mock_run.assert_not_called()


def test_dispatch_agent_rejects_every_request_when_secret_is_unset():
    with patch("dispatch_agent.settings") as mock_settings, patch("dispatch_agent.run_live_cycle") as mock_run:
        mock_settings.dispatch_webhook_secret = None
        client = app.test_client()
        response = client.post(
            "/api/dispatch_agent", json={"record": {"organization_id": 42}}, headers=AUTH_HEADERS
        )

    assert response.status_code == 401
    mock_run.assert_not_called()
