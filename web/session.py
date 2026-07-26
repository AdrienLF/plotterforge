"""The server's mutable application state, in one place.

This used to be ~10 module globals in web/server.py, rebound with `global`
statements from request handlers and worker threads alike. Collecting them here
does three things:

  * documents what the state actually *is*, in one readable object;
  * gives the lock discipline a home (see `lock`), instead of a lock that only
    guarded worker startup while everything else wrote freely;
  * lets route modules import `web.session` rather than reaching back into
    `web.server`, which is what makes splitting the routes into blueprints
    possible without an import cycle.

Deliberately a process singleton. PlotterForge is a single-user local app that
drives one piece of physical hardware; per-request sessions would imply two
users could plot at once, which is not a thing. `SESSION` below is that
singleton — but the state is reachable through an object, so a future test or
tool can build a second one in isolation.

Ownership rules, in one place because they were previously implied by four
scattered helpers:

  * `lock` guards *transitions*, not state. It is held across a check-then-act
    pair — "nothing is running, so switch project" or "no worker is alive, so
    start one" — and released immediately after. Nothing holds it for the
    duration of real work.
  * `project` may only be replaced under `lock`, via `reset_for_project`.
  * Anything that runs long enough for the user to click elsewhere must be
    registered: background threads through `watch_worker`, synchronous request
    work through `operation`. `busy_reason` is then the single answer to "may
    the open project change right now?", and the only thing a route has to ask.
  * Work registered through `operation` owns the project it captured, not
    `session.project`. Write back through `save_layers_if_current`, or check
    `project_changed` first: the guard makes a mid-flight switch a 409 rather
    than a race, but a lock this short cannot make it impossible.
  * Everything else on this object — the composed SVG, placement, undo stacks,
    the preview caches — is written unlocked from the request thread. That is
    sound only because one user drives one browser: two tabs racing on the same
    project is out of scope by design, not by accident.
"""

from __future__ import annotations

import contextlib
import itertools
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from engine.project import Project, get_or_create


@dataclass
class Session:
    """Everything the running server knows that is not on disk or in settings."""

    # The open project. Long-running work should capture this once rather than
    # re-reading it — see web.server.track_operation.
    project: Project = field(default_factory=lambda: get_or_create("default"))

    # The composed page SVG (bytes). May be stale: `composition_dirty` marks it
    # for lazy recomposition rather than rebuilding on every layer nudge.
    current_svg: bytes | None = None
    composition_dirty: bool = True

    # mm offset of the drawing from the page's top-left, for plotting.
    placement: dict = field(default_factory=lambda: {"x": 0.0, "y": 0.0})

    # Cavalry live-bridge handshake state.
    cavalry_pending: dict | None = None
    cavalry_dismissed: str | None = None

    # Per-project undo stacks, keyed by project id.
    undo_stacks: dict = field(default_factory=dict)

    # Lazily built SAM2 adapter (loading a checkpoint is slow).
    segmentation_adapter: Any = None

    # Memoised field-mask previews.
    field_preview_cache: dict = field(default_factory=dict)

    # Coordinates project transitions with worker start-up and synchronous
    # operation registration. Held only briefly at dispatch time; it is not a
    # lock on the state as a whole.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # Synchronous work in flight: operation id -> label. Guarded by its own
    # lock, always taken *inside* `lock` where both are needed.
    _operations: dict[int, str] = field(default_factory=dict, repr=False)
    _operations_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _operation_seq: Iterator[int] = field(
        default_factory=lambda: itertools.count(1), repr=False)

    # Background workers whose liveness also makes the session busy, registered
    # by web.server as `label -> is_running`. Probes rather than thread objects
    # so the module globals they read stay rebindable (tests do exactly that).
    _workers: dict[str, Callable[[], bool]] = field(default_factory=dict, repr=False)

    def reset_for_project(self, project: Project) -> Project:
        """Adopt `project` and drop everything that belonged to the old one."""
        self.project = project
        self.current_svg = None
        self.composition_dirty = True
        self.placement = {"x": 0.0, "y": 0.0}
        self.cavalry_pending = None
        self.cavalry_dismissed = None
        return project

    # ── activity ────────────────────────────────────────────────────────────

    def watch_worker(self, label: str, is_running: Callable[[], bool]) -> None:
        """Register a background worker. `label` reads back to the user in the
        409 a blocked project transition returns, so phrase it as a noun: 'a
        plot', 'a drawing run'."""
        self._workers[label] = is_running

    @contextlib.contextmanager
    def operation(self, label: str):
        """Register synchronous request work, yielding the project it began under.

        Callers should treat the yielded project as *the* project for the whole
        operation rather than re-reading `session.project`.

        `lock` is taken for the capture-and-register pair because a project
        transition holds it from its busy check through the actual switch: this
        operation either registers first and the switch returns 409, or the
        switch completes first and this operation captures the new project.
        """
        with self.lock:
            project = self.project
            op_id = next(self._operation_seq)
            with self._operations_lock:
                self._operations[op_id] = label
        try:
            yield project
        finally:
            with self._operations_lock:
                self._operations.pop(op_id, None)

    def busy_reason(self) -> str | None:
        """The label of some work in flight, or None when the session is idle.

        Background threads first: they are the longer-running of the two, so
        they are the more useful thing to name when both are true.
        """
        for label, is_running in self._workers.items():
            if is_running():
                return label
        with self._operations_lock:
            return next(iter(self._operations.values()), None)

    # ── project identity ────────────────────────────────────────────────────

    def project_changed(self, project) -> bool:
        """True if the open project moved out from under a running operation."""
        return project is not self.project

    def save_layers_if_current(self, project) -> bool:
        """Persist layers only while `project` is still the open one.

        Writing unconditionally could save a finished run into whichever
        project the user switched to, and leave the layer it belongs to
        unwritten in the one it came from.
        """
        if self.project_changed(project):
            return False
        project.save_composition_layers()
        return True


SESSION = Session()
