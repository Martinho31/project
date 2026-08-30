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
