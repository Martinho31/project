"""api/dispatch_override.py — the Vercel Function the Next.js override panel
calls. Verifies the caller's Supabase JWT, resolves their organization_id,
and calls dispatch.live.override.override_assignment."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

from dispatch_override import app  # noqa: E402


def test_dispatch_override_options_preflight_returns_204_with_cors_headers_when_configured():
    with patch("dispatch_override.settings") as mock_settings:
        mock_settings.web_app_origin = "https://example-web.vercel.app"
        client = app.test_client()
        response = client.options("/api/dispatch_override")

    assert response.status_code == 204
    assert response.headers["Access-Control-Allow-Origin"] == "https://example-web.vercel.app"
    assert response.headers["Access-Control-Allow-Headers"] == "Authorization, Content-Type"
    assert response.headers["Access-Control-Allow-Methods"] == "POST, OPTIONS"


def test_dispatch_override_omits_cors_headers_when_web_app_origin_unset():
    with patch("dispatch_override.settings") as mock_settings:
        mock_settings.web_app_origin = None
        client = app.test_client()
        response = client.options("/api/dispatch_override")

    assert response.status_code == 204
    assert "Access-Control-Allow-Origin" not in response.headers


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
