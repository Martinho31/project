"""Vercel Function the Next.js override panel's Server Action calls (Task
18). This is the ONLY write path for overrides — the browser never writes
to Supabase directly for this, since validating an override (decision
belongs to this org/run/load, is feasible, supersede-then-commit as one
unit) is exactly the kind of multi-row transactional logic RLS alone can't
express safely. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.
"""
from datetime import datetime, timezone

from flask import Flask, jsonify, request

from dispatch.config import settings
from dispatch.db.base import SessionLocal
from dispatch.live.auth import resolve_organization_id, verify_supabase_jwt
from dispatch.live.override import OverrideValidationError, override_assignment

app = Flask(__name__)


@app.after_request
def add_cors_headers(response):
    """web/ and api/ are separate Vercel projects/origins by design (see this
    module's docstring), so the browser's Content-Type/Authorization headers
    on the override POST force a CORS preflight. Without these headers on
    every response (including the OPTIONS preflight below), the browser
    blocks the request before it's ever sent — see final-review finding C1."""
    if settings.web_app_origin:
        response.headers["Access-Control-Allow-Origin"] = settings.web_app_origin
        response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    return response


@app.route("/api/dispatch_override", methods=["OPTIONS"])
def handle_override_preflight():
    return "", 204


@app.post("/api/dispatch_override")
def handle_override():
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return jsonify({"error": "missing bearer token"}), 401

    token = auth_header.removeprefix("Bearer ")
    try:
        user_id = verify_supabase_jwt(token)
    except Exception:
        return jsonify({"error": "invalid token"}), 401

    payload = request.get_json(silent=True) or {}
    run_id, load_id, decision_id = payload.get("run_id"), payload.get("load_id"), payload.get("decision_id")
    reason = payload.get("reason")
    if run_id is None or load_id is None or decision_id is None:
        return jsonify({"error": "run_id, load_id, and decision_id are required"}), 400

    with SessionLocal() as session:
        organization_id = resolve_organization_id(session, user_id)
        if organization_id is None:
            return jsonify({"error": "no organization for this user"}), 403

        try:
            new_assignment = override_assignment(
                session, organization_id=organization_id, user_id=user_id, run_id=run_id, load_id=load_id,
                decision_id=decision_id, now=datetime.now(timezone.utc), reason=reason,
            )
        except OverrideValidationError as exc:
            return jsonify({"error": str(exc)}), 422

    return jsonify({"assignment_id": new_assignment.id}), 200
