"""Rendered previews of a project's page, for the project browser grid.

Projects had no thumbnail of their own — only versions did, written at save
time by ``Project.add_version``. A grid of project cards needs one per project,
including projects that have never been opened in this process, so this renders
the same way ``POST /api/versions`` does but off a plain ``Project`` rather than
the session:

    compose_visible_svg  →  svg_to_polylines  →  render_polyline_thumbnail

Two things make that affordable for a whole grid at once. Rendering is cached
on disk under the project directory, and the cache file is *named* after a
signature of the artwork, so a stale hit is not possible and no invalidation
step has to be remembered by callers. And a single lock serializes rendering,
so twenty cards arriving together cannot start twenty concurrent flattens on
the request threads.

No flask import, by design.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from pathlib import Path

from engine.composition import compose_visible_svg
from engine.versioning import render_polyline_thumbnail
from plotter import paths as _paths

MAX_PX = 320

# Fixed, coarse, and deliberately not the user's plot settings: a card is 320px
# wide, so sampling curves finer than the pixels they land on is wasted work,
# and a thumbnail should not change appearance because someone retuned their
# machine. Reordering only affects pen-up travel, which a thumbnail cannot show.
_RENDER_SETTINGS = {"curve_step_mm": 1.0, "reordering": "none"}

_render_lock = threading.Lock()

_LOG = logging.getLogger(__name__)


def _layer_key(layer) -> dict:
    """Everything about a layer that changes how it renders."""
    key = layer.to_dict()
    # svg_path is content-addressed — layers/<id>-<sha256 of the body>.svg — so
    # it already stands in for the body, for free. Only a layer mutated in
    # memory and not yet committed lacks one; hash it directly then.
    if not key["svg_path"]:
        key["svg"] = hashlib.sha256(layer.svg.encode("utf-8")).hexdigest()
    return key


def thumbnail_signature(project) -> str:
    """A short digest of the visible artwork, or "" when there is none.

    Renaming a project does not change this, so a rename does not throw away a
    perfectly good thumbnail.
    """
    visible = [_layer_key(layer) for layer in project.composition.layers
               if layer.visible]
    if not visible:
        return ""
    blob = json.dumps(
        {"page": project.composition.page, "layers": visible},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def _render(project):
    """The page as a PIL image, or None when it flattens to nothing."""
    svg = compose_visible_svg(project.composition).encode()
    polylines = _paths.svg_to_polylines(svg, _RENDER_SETTINGS)
    if not polylines:
        # A visible raster layer with no generated paths composes to an empty
        # page: there is artwork on screen, but none a pen could draw.
        return None
    return render_polyline_thumbnail(polylines, max_px=MAX_PX)


def _prune(directory: Path, keep: str) -> None:
    for path in directory.glob("*.png"):
        if path.name == keep:
            continue
        try:
            path.unlink()
        except OSError as exc:  # pragma: no cover - disk-level failure
            _LOG.warning("could not remove stale thumbnail %s: %s", path, exc)


def ensure_thumbnail(project) -> Path | None:
    """The cached thumbnail for ``project``, rendering it first if needed.

    Returns None when the project has nothing to draw, or when rendering fails
    — a broken layer should leave one blank card, not a failed grid.
    """
    signature = thumbnail_signature(project)
    if not signature:
        return None
    target = project.thumb_dir / f"{signature}.png"
    if target.exists():
        return target
    with _render_lock:
        if target.exists():
            return target  # rendered by another request while we queued
        try:
            image = _render(project)
        except Exception:
            _LOG.exception("could not render a thumbnail for project %s", project.id)
            return None
        if image is None:
            return None
        project.thumb_dir.mkdir(parents=True, exist_ok=True)
        # Written through a sibling so a concurrent reader never sends a
        # half-written PNG.
        staged = target.with_name(f".{signature}.{uuid.uuid4().hex}.tmp")
        try:
            image.save(staged, format="PNG")
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
        _prune(project.thumb_dir, keep=target.name)
    return target
