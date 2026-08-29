"""Vercel Cron target for the backlog sweep (Task 9's run_backlog_sweep) —
see vercel.json's "crons" section for the schedule. GET, not POST: Vercel
Cron always issues a GET request."""
from datetime import datetime, timezone

from flask import Flask, jsonify

from dispatch.db.base import SessionLocal
from dispatch.live.sweep import run_backlog_sweep
from dispatch.routing.stub import StubRouteProvider  # TODO: swap for the real provider before production deploy

app = Flask(__name__)


@app.get("/api/dispatch_sweep")
def handle_sweep():
    results = run_backlog_sweep(SessionLocal, StubRouteProvider(), now=datetime.now(timezone.utc))
    return jsonify({"organizations_swept": len(results)}), 200
