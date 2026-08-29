"""Supabase Database Webhook target for a new-load INSERT (Task 14 wires up
the Postgres trigger + webhook that calls this). Runs one live dispatch
cycle for the load's organization. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.

NOTE: uses a real RouteProvider (not dispatch.routing.stub.StubRouteProvider,
which is test-only) — wire up whichever real provider the project has
configured for production routing before deploying (see README's "Swapping
providers later" section).
"""
from datetime import datetime, timezone

from flask import Flask, jsonify, request

from dispatch.db.base import SessionLocal
from dispatch.db.models.enums import TriggerReason
from dispatch.live.agent import run_live_cycle
from dispatch.routing.stub import StubRouteProvider  # TODO: swap for the real provider before production deploy

app = Flask(__name__)


@app.post("/api/dispatch_agent")
def handle_new_load():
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
