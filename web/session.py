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
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from engine.project import Project, get_or_create


@dataclass
class Session:
    """Everything the running server knows that is not on disk or in settings."""

    # The open project. Long-running work should capture this once rather than
    # re-reading it — see web.server.track_operation.
    project: Project = field(default_factory=lambda: get_or_create("default"))

    # Last engine.Drawing produced, kept for version thumbnails.
    drawing: Any = None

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

    def reset_for_project(self, project: Project) -> Project:
        """Adopt `project` and drop everything that belonged to the old one."""
        self.project = project
        self.drawing = None
        self.current_svg = None
        self.composition_dirty = True
        self.placement = {"x": 0.0, "y": 0.0}
        self.cavalry_pending = None
        self.cavalry_dismissed = None
        return project


SESSION = Session()
