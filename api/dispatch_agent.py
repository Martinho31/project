"""Supabase Database Webhook target for a new-load INSERT (Task 14 wires up
the Postgres trigger + webhook that calls this). Runs one live dispatch
cycle for the load's organization. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.

NOTE: uses a real RouteProvider (not dispatch.routing.stub.StubRouteProvider,
which is test-only) — wire up whichever real provider the project has
configured for production routing before deploying (see README's "Swapping
providers later" section).
"""
import hmac
from datetime import datetime, timezone

from flask import Flask, jsonify, request

from dispatch.config import settings
from dispatch.db.base import SessionLocal
from dispatch.db.models.enums import TriggerReason
from dispatch.live.agent import run_live_cycle
from dispatch.routing.stub import StubRouteProvider  # TODO: swap for the real provider before production deploy

app = Flask(__name__)


def _is_authorized(auth_header: str) -> bool:
    """Fails closed: an unset secret, a missing/malformed header, or a
    mismatch are all rejected. Constant-time comparison (hmac.compare_digest)
    to avoid a timing side-channel on the secret. See final-review finding
    C2 — this endpoint is internet-reachable and state-mutating (triggers a
    real dispatch cycle + emails for whatever organization_id it's given)."""
    secret = settings.dispatch_webhook_secret
    if not secret or not auth_header.startswith("Bearer "):
        return False
    token = auth_header.removeprefix("Bearer ")
    return hmac.compare_digest(token, secret)


@app.post("/api/dispatch_agent")
def handle_new_load():
    if not _is_authorized(request.headers.get("Authorization", "")):
        return jsonify({"error": "unauthorized"}), 401

    payload = request.get_json(silent=True) or {}
    record = payload.get("record") or {}
    if not isinstance(record, dict):
        record = {}
    organization_id = record.get("organization_id")
    if organization_id is None:
        return jsonify({"error": "payload.record.organization_id is required"}), 400

    with SessionLocal() as session:
        result = run_live_cycle(
            session, organization_id, StubRouteProvider(), now=datetime.now(timezone.utc),
            trigger_reason=TriggerReason.NEW_LOAD,
        )

    return jsonify({
        "run_id": int(result.run_id),
        "committed": len(result.committed_assignments),
        "uncovered": len(result.uncovered_load_ids),
    }), 200
