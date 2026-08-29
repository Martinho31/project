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
