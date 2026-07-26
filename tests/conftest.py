"""Shared test isolation.

`web.server` keeps process infrastructure in module globals and mutable
application state in its Session singleton. Every test file that touches them
hand-rolls its own setUp/tearDown save-and-restore, which is easy to get subtly
wrong: test_multipen_plot used to pop the PLOTTER_FAKE_SERIAL env var it had not
set, breaking whichever of test_fake_serial / test_serial_lock ran after it.

This autouse fixture is a safety net around every test. It does not replace the
per-file setUp/tearDown (those still express what a test *wants*); it guarantees
that whatever a test leaves behind cannot reach the next one. Fixtures wrap
unittest setUp/tearDown, so the nesting is:

    snapshot -> setUp -> test -> tearDown -> restore

Keeping this green is what makes the planned Session refactor tractable: once
state moves off the module, only this file has to change rather than eleven
test files at once.
"""
import os

import pytest

# Infrastructure globals rebound with `x = ...` — snapshot the reference,
# restore the reference.
_REBOUND = (
    "cfg",
    "_plot_thread",
    "_process_thread",
    "PLOT_JOB_PATH",
    "PLOT_PATHS_CACHE",
    "SETTINGS_PATH",
    "_tessellation_library",
    "_tessellation_session_root",
    "_shape_library",
    "_shape_session_root",
)

# Mutable containers — snapshot a copy, restore the contents in place so any
# reference a test captured stays valid.
_CONTAINERS = ("_operations", "_last_events")

# Session attributes intentionally replace the old state globals. Scalar and
# reference-valued fields can be rebound; containers are restored in place.
_SESSION_REBOUND = (
    "project",
    "current_svg",
    "composition_dirty",
    "placement",
    "cavalry_pending",
    "cavalry_dismissed",
    "segmentation_adapter",
)
_SESSION_CONTAINERS = ("undo_stacks", "field_preview_cache", "_operations")

_EVENTS = ("_stop_event", "_export_stop_event", "_pen_change_event")


@pytest.fixture(autouse=True)
def _isolate_server_globals():
    # Lazy: engine-only test runs should not pay for importing the Flask app
    # (which builds the default project under ~/.plotterforge at import time).
    server = __import__("sys").modules.get("web.server")
    if server is None:
        yield
        return

    rebound = {name: getattr(server, name) for name in _REBOUND if hasattr(server, name)}
    containers = {
        name: getattr(server, name).copy()
        for name in _CONTAINERS
        if hasattr(server, name)
    }
    events = {
        name: getattr(server, name).is_set()
        for name in _EVENTS
        if hasattr(server, name)
    }
    fake_serial = os.environ.get("PLOTTER_FAKE_SERIAL")
    writes = list(getattr(server, "_FAKE_SERIAL_WRITES", []))
    session_rebound = {
        name: getattr(server.SESSION, name)
        for name in _SESSION_REBOUND
    }
    session_containers = {
        name: getattr(server.SESSION, name).copy()
        for name in _SESSION_CONTAINERS
    }

    try:
        yield
    finally:
        for name, value in rebound.items():
            setattr(server, name, value)
        for name, value in containers.items():
            live = getattr(server, name)
            live.clear()
            live.update(value)
        for name, value in session_rebound.items():
            setattr(server.SESSION, name, value)
        for name, value in session_containers.items():
            live = getattr(server.SESSION, name)
            live.clear()
            live.update(value)
        for name, was_set in events.items():
            event = getattr(server, name)
            event.set() if was_set else event.clear()
        if fake_serial is None:
            os.environ.pop("PLOTTER_FAKE_SERIAL", None)
        else:
            os.environ["PLOTTER_FAKE_SERIAL"] = fake_serial
        if hasattr(server, "_FAKE_SERIAL_WRITES"):
            server._FAKE_SERIAL_WRITES[:] = writes

        # A leaked serial lock would deadlock every later plot test with a
        # 35s timeout rather than an obvious failure, so surface it loudly.
        lock = getattr(server, "_serial_lock", None)
        if lock is not None and lock.locked():
            lock.release()
            raise AssertionError(
                "test leaked the serial lock — a PlotterConn was not closed, "
                "or /api/manual returned without releasing"
            )
