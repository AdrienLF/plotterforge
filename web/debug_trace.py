"""Opt-in, redacted browser action traces for debugging user journeys.

The normal log describes server operations. This trace adds the missing browser
side of the story: meaningful UI events, API outcomes, errors, and compact state
transitions. It is disabled unless the launcher sets
``PLOTTER_DEBUG_ACTIONS=1``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Blueprint, Flask, g, jsonify, request

_MAX_BATCH_BYTES = 256_000
_MAX_BATCH_EVENTS = 100
_MAX_DEPTH = 6
_MAX_ITEMS = 100
_MAX_STRING = 500
_REDACTED = "[redacted]"
_SENSITIVE_KEYS = {
    "authorization",
    "body",
    "cookie",
    "data_url",
    "filename",
    "file_name",
    "html",
    "password",
    "payload",
    "secret",
    "svg",
    "text_input",
    "token",
    "value",
}
_SENSITIVE_FRAGMENTS = (
    "authorization",
    "cookie",
    "data_url",
    "password",
    "secret",
    "token",
)


def _enabled(value: object) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def action_trace_defaults() -> dict[str, object]:
    """Read launcher-facing environment settings at app construction time."""
    return {
        "ACTION_TRACE_ENABLED": _enabled(os.environ.get("PLOTTER_DEBUG_ACTIONS")),
        "ACTION_TRACE_FILE": os.environ.get("PLOTTER_DEBUG_ACTION_FILE") or None,
    }


def _is_sensitive_key(key: object) -> bool:
    normalized = str(key).strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or any(
        fragment in normalized for fragment in _SENSITIVE_FRAGMENTS
    )


def _sanitize(value: Any, depth: int = 0) -> Any:
    """Bound arbitrary client JSON and redact fields that may contain content."""
    if depth >= _MAX_DEPTH:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value.replace("\r", " ").replace("\n", " ")[:_MAX_STRING]
    if isinstance(value, list):
        return [_sanitize(item, depth + 1) for item in value[:_MAX_ITEMS]]
    if isinstance(value, dict):
        clean = {}
        for key, item in list(value.items())[:_MAX_ITEMS]:
            safe_key = str(key)[:80]
            clean[safe_key] = (
                _REDACTED
                if _is_sensitive_key(safe_key)
                else _sanitize(item, depth + 1)
            )
        return clean
    return str(value)[:_MAX_STRING]


class ActionTrace:
    """One append-only JSONL file per debug server session."""

    def __init__(self, path: Path):
        self.path = path
        self.session_id = "debug_" + uuid.uuid4().hex[:10]
        self._lock = threading.Lock()
        self._sequence = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        self._append_many(
            [
                {
                    "kind": "session.start",
                    "server_ts": _utc_now(),
                    "session_id": self.session_id,
                }
            ]
        )

    def _append_many(self, events: list[dict[str, Any]]) -> None:
        # Open per batch so factory tests and Windows shutdown never retain an
        # open handle. The lock around callers keeps concurrent batches ordered.
        with self.path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(
                    json.dumps(
                        event, ensure_ascii=False, separators=(",", ":")
                    )
                    + "\n"
                )

    def record(self, events: list[dict[str, Any]], request_id: str | None) -> int:
        with self._lock:
            records: list[dict[str, Any]] = []
            for raw in events:
                self._sequence += 1
                event = _sanitize(raw)
                event["server_ts"] = _utc_now()
                event["session_id"] = self.session_id
                event["sequence"] = self._sequence
                if request_id:
                    event["ingest_request_id"] = request_id
                records.append(event)
            if records:
                self._append_many(records)
        return len(events)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _default_path() -> Path:
    # Keep the normal, disabled app factory free of project/workspace imports.
    from engine.project import WORKSPACE

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return WORKSPACE / "logs" / f"debug-actions-{stamp}-{uuid.uuid4().hex[:6]}.jsonl"


def install_action_trace(app: Flask) -> None:
    """Install debug discovery/ingest endpoints on a factory-built app."""
    enabled = bool(app.config.get("ACTION_TRACE_ENABLED"))
    trace = None
    if enabled:
        configured = app.config.get("ACTION_TRACE_FILE")
        trace = ActionTrace(Path(configured) if configured else _default_path())
        logging.getLogger("plotter").info(
            "debug.actions.enabled",
            extra={
                "fields": {
                    "file": str(trace.path),
                    "session_id": trace.session_id,
                }
            },
        )
    app.extensions["plotter_action_trace"] = trace

    debug = Blueprint("debug_trace", __name__)

    @debug.get("/api/debug/config")
    def debug_config():
        response = jsonify(
            enabled=trace is not None,
            session_id=trace.session_id if trace else None,
            file=str(trace.path) if trace else None,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @debug.post("/api/debug/actions")
    def debug_actions():
        if trace is None:
            return "", 204
        if (
            request.content_length is not None
            and request.content_length > _MAX_BATCH_BYTES
        ):
            return jsonify(error="Action trace batch is too large"), 413
        data = request.get_json(silent=True)
        events = data.get("events") if isinstance(data, dict) else None
        if not isinstance(events, list):
            return jsonify(error="Expected an events array"), 400
        if len(events) > _MAX_BATCH_EVENTS:
            return jsonify(error="Too many action trace events"), 400
        valid = [event for event in events if isinstance(event, dict)]
        count = trace.record(valid, getattr(g, "request_id", None))
        return jsonify(ok=True, recorded=count)

    app.register_blueprint(debug)
