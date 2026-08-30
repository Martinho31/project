"""api/dispatch_sweep.py — the Vercel Cron target for the backlog sweep."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

from dispatch_sweep import app  # noqa: E402

AUTH_HEADERS = {"Authorization": "Bearer test-cron-secret"}


def test_dispatch_sweep_calls_run_backlog_sweep():
    with patch("dispatch_sweep.settings") as mock_settings, patch("dispatch_sweep.run_backlog_sweep") as mock_sweep:
        mock_settings.cron_secret = "test-cron-secret"
        mock_sweep.return_value = []
        client = app.test_client()
        response = client.get("/api/dispatch_sweep", headers=AUTH_HEADERS)

    assert response.status_code == 200
    mock_sweep.assert_called_once()


def test_dispatch_sweep_rejects_a_missing_authorization_header():
    with patch("dispatch_sweep.settings") as mock_settings, patch("dispatch_sweep.run_backlog_sweep") as mock_sweep:
        mock_settings.cron_secret = "test-cron-secret"
        client = app.test_client()
        response = client.get("/api/dispatch_sweep")

    assert response.status_code == 401
    mock_sweep.assert_not_called()


def test_dispatch_sweep_rejects_a_wrong_bearer_token():
    with patch("dispatch_sweep.settings") as mock_settings, patch("dispatch_sweep.run_backlog_sweep") as mock_sweep:
        mock_settings.cron_secret = "test-cron-secret"
        client = app.test_client()
        response = client.get("/api/dispatch_sweep", headers={"Authorization": "Bearer wrong-secret"})

    assert response.status_code == 401
    mock_sweep.assert_not_called()


def test_dispatch_sweep_rejects_every_request_when_secret_is_unset():
    with patch("dispatch_sweep.settings") as mock_settings, patch("dispatch_sweep.run_backlog_sweep") as mock_sweep:
        mock_settings.cron_secret = None
        client = app.test_client()
        response = client.get("/api/dispatch_sweep", headers=AUTH_HEADERS)

    assert response.status_code == 401
    mock_sweep.assert_not_called()
