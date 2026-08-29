"""Vercel Cron target for the backlog sweep (Task 9's run_backlog_sweep) —
see vercel.json's "crons" section for the schedule. GET, not POST: Vercel
Cron always issues a GET request."""
import hmac
from datetime import datetime, timezone

from flask import Flask, jsonify, request

from dispatch.config import settings
from dispatch.db.base import SessionLocal
from dispatch.live.sweep import run_backlog_sweep
from dispatch.routing.stub import StubRouteProvider  # TODO: swap for the real provider before production deploy

app = Flask(__name__)


def _is_authorized(auth_header: str) -> bool:
    """Fails closed: an unset secret, a missing/malformed header, or a
    mismatch are all rejected. Constant-time comparison (hmac.compare_digest)
    to avoid a timing side-channel on the secret. Matches the CRON_SECRET
    convention Vercel Cron sends automatically as
    `Authorization: Bearer $CRON_SECRET` when CRON_SECRET is set on the
    project. See final-review finding C2 — this GET sweeps every org with a
    backlog, a free cross-tenant compute/email trigger if left open."""
    secret = settings.cron_secret
    if not secret or not auth_header.startswith("Bearer "):
        return False
    token = auth_header.removeprefix("Bearer ")
    return hmac.compare_digest(token, secret)


@app.get("/api/dispatch_sweep")
def handle_sweep():
    if not _is_authorized(request.headers.get("Authorization", "")):
        return jsonify({"error": "unauthorized"}), 401

    results = run_backlog_sweep(SessionLocal, StubRouteProvider(), now=datetime.now(timezone.utc))
    return jsonify({"organizations_swept": len(results)}), 200
