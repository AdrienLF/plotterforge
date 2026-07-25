"""SVG -> plotter polylines: flattening, reordering, estimation.

Pure geometry with no Flask, no serial and no module-level state. It used to
live in web/server.py, which meant `profiling/` and `tools/` could not touch a
path-flattening routine without importing the whole Flask app and booting a
default project.

Cancellation is injected rather than read from a global: pass any object with
`.is_set()` as `stop_event`, or None for an uninterruptible run.
"""

from __future__ import annotations

import math
import os
import re
import tempfile

import svgelements as se

from engine import accel
from engine.geometry import clip_polyline_polygon
from engine.layer_clip import iter_drawables_with_clips, prune_clip_levels

# Mirrors web.server.DEFAULT_REORDERING. Duplicated deliberately: importing
# the server's settings dict here would reintroduce exactly the Flask dependency
# this module exists to shed.
DEFAULT_REORDERING = "nearest"

def _parse_length(val, default_mm):
    """Parse SVG length string → mm."""
    FACTORS = {'mm': 1, 'cm': 10, 'in': 25.4, 'px': 25.4 / 96,
                'pt': 25.4 / 72, 'pc': 25.4 / 6}
    s = str(val).strip()
    for unit, f in FACTORS.items():
        if s.endswith(unit):
            try:
                return float(s[:-len(unit)]) * f
            except ValueError:
                pass
    try:
        return float(s) * (25.4 / 96)   # assume px
    except ValueError:
        return default_mm

class ArcPath(list):
    """A polyline that may carry circular-arc metadata.

    It behaves exactly like a ``list`` of (x, y) points everywhere (reordering,
    estimation, resume accounting), but when ``arc`` is set the plot worker can
    emit a single native Grbl ``G2`` instead of dozens of ``G1`` segments. If the
    tag is ever lost the polygon points still draw the circle correctly.
    """
    arc = None  # {'cx', 'cy', 'r'} in machine mm, or None

    def __reduce__(self):  # preserve `arc` across the pickle paths cache
        return (_rebuild_path, (list(self), self.arc))


def _rebuild_path(items, arc):
    p = ArcPath(items)
    p.arc = arc
    return p


def _clone(poly):
    arc = getattr(poly, 'arc', None)
    if arc is None:
        return list(poly)
    p = ArcPath(poly)
    p.arc = arc
    return p


def _rev(poly):
    arc = getattr(poly, 'arc', None)
    if arc is not None:
        p = ArcPath(poly)        # a circle reversed is the same circle
        p.arc = arc
        return p
    return list(reversed(poly))


def _circle_meta(element, se, px_to_mm):
    """Return (cx, cy, r) in machine mm for a circular Circle/Ellipse, else None.

    Fast path: svgelements already resolves transforms into the element's
    cx/cy/rx/ry, so for a true circle we can skip the comparatively expensive
    ``bbox()`` (which walks the flattened path). Anything non-circular,
    degenerate, or non-finite falls back to the original bbox logic.
    """
    if not isinstance(element, (se.Circle, se.Ellipse)):
        return None
    try:
        cx, cy = float(element.cx), float(element.cy)
        rx, ry = float(element.rx), float(element.ry)
        resolved = all(math.isfinite(v) for v in (cx, cy, rx, ry))
    except (AttributeError, TypeError, ValueError):
        resolved = False
    if resolved and rx > 0 and ry > 0 and abs(rx - ry) <= 0.02 * max(rx, ry):
        return cx * px_to_mm, -(cy * px_to_mm), ((rx + ry) / 2) * px_to_mm
    try:
        bb = element.bbox()
    except Exception:
        return None
    if not bb:
        return None
    x0, y0, x1, y1 = bb
    w_, h_ = x1 - x0, y1 - y0
    if w_ <= 0 or h_ <= 0 or abs(w_ - h_) > 0.02 * max(w_, h_):
        return None  # degenerate or non-circular (ellipse) -> let it flatten
    cx = (x0 + x1) / 2 * px_to_mm
    cy = -((y0 + y1) / 2) * px_to_mm
    r = (w_ / 2) * px_to_mm
    return cx, cy, r


def svg_to_polylines(svg_bytes, settings, on_progress=None, stop_event=None):
    """
    Parse SVG → polylines in machine mm coords (X right, Y negative = down).
    svgelements handles all transforms; coordinates come out as 96 dpi px.
    Curves are sampled with direct float math (avoids seg.point() overhead).
    on_progress(done, total) is called after each element.
    """
    try:
        import svgelements as se
    except ImportError:
        raise RuntimeError('svgelements not installed. Run: uv add svgelements')

    PX_TO_MM = 25.4 / 96
    step_px  = float(settings.get('curve_step_mm', 0.5)) / PX_TO_MM

    with tempfile.NamedTemporaryFile(suffix='.svg', delete=False) as f:
        f.write(svg_bytes)
        tmp = f.name
    try:
        svg_doc = se.SVG.parse(tmp)
    finally:
        os.unlink(tmp)

    # Each drawable is paired with its active SVG clip-path polygons (Cavalry
    # masks arrive as <clipPath> groups, which svgelements does not render).
    drawable = list(iter_drawables_with_clips(svg_doc))
    total_el = len(drawable)

    polylines = []

    for idx, (element, clip_levels) in enumerate(drawable):
        if on_progress:
            on_progress(idx, total_el)
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError('__stopped__')

        # Export-only decorations (e.g. the page-background rect) never plot.
        if (getattr(element, 'values', None) or {}).get('data-plot') == 'skip':
            continue

        if clip_levels:
            try:
                el_bbox = element.bbox()
            except Exception:
                el_bbox = None
            clip_levels = prune_clip_levels(clip_levels, el_bbox)
        # Clip polygons in machine mm (Y negative = down), matching the
        # polyline coordinates built below.
        mm_levels = [[[(x * PX_TO_MM, -(y * PX_TO_MM)) for x, y in ring] for ring in lv]
                     for lv in clip_levels]

        # True circles become a single native G2 arc at plot time. Keep a polygon
        # of points for travel ordering / estimation / resume accounting, and tag
        # it with the arc so the draw loop can replace the segments with one G2.
        # A clipped circle can't stay a native arc — flatten and clip instead.
        circ = None if mm_levels else _circle_meta(element, se, PX_TO_MM)
        if circ is not None:
            cx, cy, r = circ
            m = min(48, max(12, int(2 * math.pi * r / max(1e-6, step_px * PX_TO_MM))))
            pts = [(cx + r * math.cos(2 * math.pi * i / m),
                    cy + r * math.sin(2 * math.pi * i / m)) for i in range(m + 1)]
            ring = ArcPath(pts)
            ring.arc = {'cx': cx, 'cy': cy, 'r': r}
            polylines.append(ring)
            continue

        try:
            segs = list(element.segments())
        except Exception:
            continue

        el_polys = []
        current = []
        for seg in segs:
            name = type(seg).__name__

            if name == 'Move':
                if len(current) >= 2:
                    el_polys.append(current)
                p = seg.end
                current = [(p.x * PX_TO_MM, -(p.y * PX_TO_MM))]

            elif name == 'Close':
                if current:
                    current.append(current[0])
                if len(current) >= 2:
                    el_polys.append(current)
                current = []

            elif name == 'Line':
                # Straight line — plotter draws these natively, no sampling needed
                p = seg.end
                current.append((p.x * PX_TO_MM, -(p.y * PX_TO_MM)))

            elif name == 'CubicBezier':
                # Direct de Casteljau — avoids seg.point() overhead on slow ARM
                x0, y0 = seg.start.x,    seg.start.y
                x1, y1 = seg.control1.x, seg.control1.y
                x2, y2 = seg.control2.x, seg.control2.y
                x3, y3 = seg.end.x,      seg.end.y
                chord = ((x3-x0)**2 + (y3-y0)**2) ** 0.5
                n = max(1, int(chord * 1.5 / step_px))
                for i in range(1, n + 1):
                    t = i / n; mt = 1.0 - t
                    b0 = mt*mt*mt; b1 = 3*mt*mt*t; b2 = 3*mt*t*t; b3 = t*t*t
                    current.append((
                        (b0*x0 + b1*x1 + b2*x2 + b3*x3) * PX_TO_MM,
                        -(b0*y0 + b1*y1 + b2*y2 + b3*y3) * PX_TO_MM,
                    ))

            elif name == 'QuadraticBezier':
                x0, y0 = seg.start.x,   seg.start.y
                x1, y1 = seg.control.x, seg.control.y
                x2, y2 = seg.end.x,     seg.end.y
                chord = ((x2-x0)**2 + (y2-y0)**2) ** 0.5
                n = max(1, int(chord * 1.5 / step_px))
                for i in range(1, n + 1):
                    t = i / n; mt = 1.0 - t
                    b0 = mt*mt; b1 = 2*mt*t; b2 = t*t
                    current.append((
                        (b0*x0 + b1*x1 + b2*x2) * PX_TO_MM,
                        -(b0*y0 + b1*y1 + b2*y2) * PX_TO_MM,
                    ))

            else:
                # Arc or unknown — fall back to svgelements
                try:
                    seg_len = seg.length()
                except Exception:
                    seg_len = step_px
                n = max(1, int(seg_len / step_px))
                for i in range(1, n + 1):
                    p = seg.point(i / n)
                    current.append((p.x * PX_TO_MM, -(p.y * PX_TO_MM)))

        if len(current) >= 2:
            el_polys.append(current)

        if mm_levels:
            # Rings within a level union (multi-shape clipPath); levels intersect
            # (nested clip-path groups). ponytail: overlapping rings in one level
            # may duplicate sub-segments; dedupe if that ever shows on paper.
            for pl in el_polys:
                pieces = [pl]
                for lv in mm_levels:
                    pieces = [sub for p in pieces for ring in lv
                              for sub in clip_polyline_polygon(p, ring)]
                polylines.extend(p for p in pieces if len(p) >= 2)
        else:
            polylines.extend(el_polys)

    if on_progress:
        on_progress(total_el, total_el)

    try:
        merge_tol = float((settings or {}).get('merge_tolerance_mm', 0) or 0)
    except (TypeError, ValueError):
        merge_tol = 0.0
    if merge_tol > 0:
        from engine.chain import chain_polylines
        polylines = chain_polylines(polylines, merge_tol)

    reordering = _reordering_mode(settings)
    if reordering != 'none':
        polylines = _reorder(polylines, reordering)

    return polylines

def _reordering_mode(settings):
    """Normalize legacy numeric and current named reordering settings."""
    raw = (settings or {}).get('reordering', DEFAULT_REORDERING)
    if isinstance(raw, bool):
        return 'nearest' if raw else 'none'
    if isinstance(raw, (int, float)):
        return {0: 'none', 1: 'nearest', 2: 'nearest_reversible', 3: 'two_opt'}.get(int(raw), 'nearest')
    key = str(raw).strip().lower().replace('-', '_').replace(' ', '_')
    aliases = {
        '0': 'none',
        'off': 'none',
        'false': 'none',
        'preserve': 'none',
        '1': 'nearest',
        'nearest_neighbor': 'nearest',
        'nearest_neighbour': 'nearest',
        'nearest': 'nearest',
        '2': 'nearest_reversible',
        'nearest_reverse': 'nearest_reversible',
        'nearest_reversible': 'nearest_reversible',
        'reversible': 'nearest_reversible',
        '3': 'two_opt',
        '2opt': 'two_opt',
        '2_opt': 'two_opt',
        'twoopt': 'two_opt',
        'two_opt': 'two_opt',
    }
    return aliases.get(key, 'nearest')

def _reorder(polylines, mode='nearest'):
    """Reorder paths to reduce pen-up travel."""
    if not polylines:
        return polylines
    mode = _reordering_mode({'reordering': mode})
    if mode == 'none':
        return [_clone(poly) for poly in polylines]
    if mode == 'nearest_reversible':
        return _reorder_nearest_reversible(polylines)
    if mode == 'two_opt':
        return _reorder_two_opt(polylines)
    return _reorder_nearest(polylines)

def _reorder_nearest(polylines):
    # Vectorised greedy nearest-neighbour (GPU for very dense drawings). Identical
    # tour to the old O(n^2) python loop; ~7x faster at a few thousand dots.
    if len(polylines) < 2:
        return list(polylines)
    order = accel.greedy_nearest_order([p[0] for p in polylines],
                                       [p[-1] for p in polylines])
    return [polylines[i] for i in order]

def _reorder_nearest_reversible(polylines):
    remaining = [_clone(poly) for poly in polylines]
    ordered = []
    pos = (0.0, 0.0)
    while remaining:
        best = None
        for i, poly in enumerate(remaining):
            start_d = _dist2(pos, poly[0])
            end_d = _dist2(pos, poly[-1])
            candidate = (min(start_d, end_d), i, end_d < start_d)
            if best is None or candidate < best:
                best = candidate
        _, idx, reverse = best
        poly = remaining.pop(idx)
        if reverse:
            poly = _rev(poly)
        ordered.append(poly)
        pos = poly[-1]
    return ordered

def _reorder_two_opt(polylines):
    ordered = _reorder_nearest_reversible(polylines)
    n = len(ordered)
    if n < 3:
        return ordered

    # A 2-opt pass over open paths. Reversing a route slice also reverses each
    # path so the pen-down drawing direction remains continuous through the slice.
    max_passes = 2
    window = n if n <= 400 else 250
    origin = (0.0, 0.0)
    for _ in range(max_passes):
        improved = False
        for i in range(n - 1):
            before = origin if i == 0 else ordered[i - 1][-1]
            start_i = ordered[i][0]
            limit = min(n, i + window + 1)
            for k in range(i + 1, limit):
                after = origin if k == n - 1 else ordered[k + 1][0]
                old = _dist2(before, start_i) + _dist2(ordered[k][-1], after)
                new = _dist2(before, ordered[k][-1]) + _dist2(start_i, after)
                if new + 1e-9 < old:
                    ordered[i:k + 1] = [_rev(poly) for poly in reversed(ordered[i:k + 1])]
                    improved = True
                    break
            if improved:
                break
        if not improved:
            break
    return ordered

def _dist2(a, b):
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2

def _dist(a, b):
    return math.sqrt(_dist2(a, b))
