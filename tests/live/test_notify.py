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
