import os, json, threading, queue, time, tempfile, re, io, zipfile, math, base64, uuid, pickle, hashlib, logging, shutil
import contextlib, itertools
from pathlib import Path
from xml.etree import ElementTree as ET

import serial
from flask import (
    Blueprint, current_app, request, jsonify, Response, stream_with_context,
    send_file, send_from_directory, g,
)

from web.app import AppComponents, create_app
from web import obslog
from web.obslog import WideEvent
from web.routes.projects import ProjectRouteDeps, create_project_routes
from web.session import SESSION

from integrations.sam2 import LocalSam2Adapter
from plotter import grbl as _grbl, paths as _paths

from engine import accel, fields, svg_io
from engine.canvas import DrawingArea, AREA_PRESETS
from engine.pens import DrawingSet, PEN_LIBRARIES, library_pens
from engine.params import schema_json, validate
from engine.pfm import REGISTRY, get as get_pfm, list_pfms
from engine.pfm.tessellation import replace_tessellation_pattern
from engine.pfm.shape_dither import replace_shape_pfm
from engine.shape_library import (
    MAX_STATES as SHAPE_MAX_STATES,
    ShapeLibrary,
    ShapeValidationError,
)
from engine.tessellation_library import (
    MAX_SVG_BYTES,
    MAX_TOTAL_BYTES,
    PatternValidationError,
    TessellationLibrary,
)
from engine.generate import GENERATORS, get_generator, list_generators
from engine.genframe import apply_framework
from engine.composition import (
    Composition, compose_visible_svg, layer_svg_zip, normalize_svg_to_page,
    parse_svg_size_mm, replace_selected_layer,
)
from engine.geometry import clip_polyline_polygon
from engine.layer_clip import iter_drawables_with_clips, prune_clip_levels
from engine.regions import mask_bbox
from engine import project as project_mod
from engine.project import VersionSnapshotError, get_or_create
from engine.versioning import render_polyline_thumbnail

routes = Blueprint('routes', __name__)

# ── Wide-event request logging ──────────────────────────────────────────────────
# One `http.request` line per request, correlated to worker runs by request_id.
# High-frequency polling routes are suppressed to keep the log signal:noise high.
LOG = obslog.configure()
_LOG_SUPPRESS_PATHS = {
    '/api/stream', '/api/plot/estimate', '/api/plot/job', '/favicon.ico',
}


def _wide_event_start():
    g.request_id = request.headers.get('X-Request-Id') or obslog.new_request_id()
    g.wide = WideEvent('http.request', g.request_id)
    g.wide_suppress = request.path in _LOG_SUPPRESS_PATHS


def _wide_event_finish(resp):
    wide = getattr(g, 'wide', None)
    if wide is not None:
        resp.headers['X-Request-Id'] = g.request_id
        if not getattr(g, 'wide_suppress', False):
            wide.set(method=request.method, path=request.path,
                     status=resp.status_code, len=resp.calculate_content_length())
            wide.emit('success' if resp.status_code < 500 else 'error')
    return resp


def _wide_event_teardown(exc):
    # Catch unhandled 500s where after_request never ran.
    wide = getattr(g, 'wide', None)
    if exc is not None and wide is not None and not wide._emitted:
        wide.set(method=request.method, path=request.path, status=500)
        wide.emit('error', level=logging.ERROR, error=str(exc))


def _params_summary(params, limit=120):
    """Compact `k=v,k=v` of scalar params — enough to reproduce a run, not the world."""
    if not isinstance(params, dict):
        return '-'
    parts = [f'{k}={v}' for k, v in sorted(params.items())
             if isinstance(v, (int, float, str, bool))]
    s = ','.join(parts)
    return s[:limit] if s else '-'


# ── Settings ──────────────────────────────────────────────────────────────────

# Plotter state lives alongside projects in the workspace rather than as loose
# dotfiles in $HOME. _migrate_home_dotfiles below moves any pre-existing ones.
_STATE_DIR = project_mod.WORKSPACE / 'state'
SETTINGS_PATH = _STATE_DIR / 'plotter-settings.json'
PLOT_JOB_PATH = _STATE_DIR / 'resume-job.json'
PLOT_PATHS_CACHE = _STATE_DIR / 'paths-cache.pkl'

_LEGACY_DOTFILES = {
    SETTINGS_PATH: Path.home() / '.plotter_settings.json',
    PLOT_JOB_PATH: Path.home() / '.plotter_resume_job.json',
    PLOT_PATHS_CACHE: Path.home() / '.plotter_paths_cache.pkl',
}


def _migrate_home_dotfiles():
    """One-time move of the pre-workspace dotfiles. Mirrors
    engine.project._migrate_legacy_workspace so an upgrade keeps your machine
    settings and any resumable plot job."""
    try:
        _STATE_DIR.mkdir(parents=True, exist_ok=True)
        for new, old in _LEGACY_DOTFILES.items():
            if old.exists() and not new.exists():
                old.replace(new)
    except OSError as exc:  # a read-only home must not stop the server booting
        logging.getLogger('plotter.server').warning(
            'could not migrate legacy dotfiles: %s', exc)


_migrate_home_dotfiles()

# Default port: the Pi-connected plotter reached over Tailscale via its socat
# bridge. Overridable with PLOTTER_PORT_URL so the address is not baked into
# the source; '/dev/ttyACM0' is right when the server runs on the Pi itself.
PI_BRIDGE_PORT = os.environ.get('PLOTTER_PORT_URL', 'socket://plotter.local:4000')
LEGACY_USB_PORT = '/dev/ttyACM0'
# Shortcut buttons in the Plotter ▸ Setup tab, served to the frontend so the
# addresses are configurable in one place rather than hardcoded in the UI.
PORT_PRESETS = [
    {'id': 'bridge', 'label': 'Network bridge', 'port': PI_BRIDGE_PORT},
    {'id': 'usb', 'label': 'USB', 'port': LEGACY_USB_PORT},
]
_LOCAL_PTY = os.environ.get('PLOTTER_LOCAL_PTY')
if _LOCAL_PTY:
    PORT_PRESETS.insert(0, {'id': 'pty', 'label': 'Local PTY', 'port': _LOCAL_PTY})

DEFAULTS = {
    # Reach the Pi-connected plotter over Tailscale via its socat bridge.
    # Use '/dev/ttyACM0' instead when the server runs on the Pi itself.
    'port':            PI_BRIDGE_PORT,
    # Removed: 'paper_width' / 'paper_height'. They were a third, independent
    # copy of the page size with their own preset picker in the Plotter panel,
    # and nothing in the backend ever read them — not the plot pipeline, not the
    # estimator, not the serial driver. Page size now comes from the drawing
    # area alone (see Project.sync_page_from_area). Also removed 'auto_rotate',
    # declared here and never read anywhere.
    'pen_pos_up':      0.5,
    'pen_pos_down':    2.0,
    'speed_pendown':   2000,
    'speed_penup':     8000,
    'pen_rate_raise':  5000,
    'pen_rate_lower':  5000,
    'pen_delay_up':    0,
    'pen_delay_down':  0,
    'reordering':      'nearest',
    'merge_tolerance_mm': 0.0,
    'copies':          1,
    'page_delay':      15,
    'curve_step_mm':   0.5,
    'sam_model':       'sam2.1_hiera_tiny',
}

def load_cfg():
    s = DEFAULTS.copy()
    if SETTINGS_PATH.exists():
        try:
            s.update(json.loads(SETTINGS_PATH.read_text()))
        except Exception:
            pass
    if s.get('port') == LEGACY_USB_PORT and DEFAULTS['port'] == PI_BRIDGE_PORT:
        s['port'] = PI_BRIDGE_PORT
    return s

def save_cfg(s):
    SETTINGS_PATH.write_text(json.dumps(s, indent=2))

cfg = load_cfg()

# ── Global state ──────────────────────────────────────────────────────────────

_plot_thread = None
_stop_event  = threading.Event()
# Set by /api/plot/confirm-pen when the operator confirms a pen swap; the multi-pen
# worker blocks on this between pens. Cleared before each prompt.
_pen_change_event = threading.Event()
# Separate from the plot stop so cancelling an export never aborts a running plot.
_export_stop_event = threading.Event()
_subscribers = set()
_subscribers_lock = threading.Lock()
_last_events = {}

# ── PlotterForge state (image → PFM → drawing) ───────────────────────────────────────
_process_thread = None

# Cavalry tessellation bakes are staged outside projects so a complete pattern
# can be validated and installed atomically before it enters PFM discovery.
_tessellation_library = TessellationLibrary(project_mod.WORKSPACE / 'tessellations')
_tessellation_session_root = project_mod.WORKSPACE / 'tessellation-imports'
_TESSELLATION_SESSION_TTL = 60 * 60

for _custom_tessellation in _tessellation_library.load_all():
    try:
        replace_tessellation_pattern(_custom_tessellation)
    except Exception:
        LOG.exception('Could not register tessellation package %s',
                      _custom_tessellation.id)

# Custom dither shapes follow the same staged-import lifecycle.
_shape_library = ShapeLibrary(project_mod.WORKSPACE / 'shapes')
_shape_session_root = project_mod.WORKSPACE / 'shape-imports'

for _custom_shape in _shape_library.load_all():
    try:
        replace_shape_pfm(_custom_shape)
    except Exception:
        LOG.exception('Could not register shape package %s', _custom_shape.id)

def _project_public(p):
    has_image = bool(p.image_path and p.image_path.exists())
    image_w = image_h = 0
    if has_image:
        try:
            from PIL import Image

            with Image.open(p.image_path) as image:
                image_w, image_h = image.size
        except Exception:
            image_w = image_h = 0
    return {
        'id': p.id,
        'name': p.name,
        'image_name': p.image_name,
        'image_url': f'/api/source-image?v={int(time.time() * 1000)}' if has_image else None,
        'image_width': image_w,
        'image_height': image_h,
        'selected_region_id': getattr(p, 'selected_region_id', None),
    }

def _switch_project(pid):
    # reset_for_project drops the drawing, composed SVG, placement and any
    # parked Cavalry frame — all of which belonged to the outgoing project.
    _reset_events('proc', 'state')
    SESSION.reset_for_project(get_or_create(pid))
    _sync_current_svg_from_composition()
    return SESSION.project

def _project_transition_blocked():
    if ((_process_thread and _process_thread.is_alive())
            or (_plot_thread and _plot_thread.is_alive())
            or _busy_operations()):
        return jsonify(error='Project transition blocked while work is active'), 409
    return None


# ── In-flight synchronous operations ──────────────────────────────────────────
# The two thread globals above only cover work that runs on a background thread.
# Per-layer pathfinding runs straight in the Flask request thread and was
# invisible to the transition guard. A project switch landing in the middle of
# it left the handler holding objects from the old project while every fresh
# `SESSION.project` read returned the new one.
_operations: dict[int, str] = {}   # id -> project id it started under
_operations_lock = threading.Lock()
_operation_seq = itertools.count(1)


def _busy_operations() -> bool:
    with _operations_lock:
        return bool(_operations)


@contextlib.contextmanager
def track_operation():
    """Register a synchronous operation, yielding the project it began under.

    Callers should treat the yielded project as *the* project for the whole
    operation rather than re-reading the global, and check
    ``operation_project_changed`` before writing anything back.
    """
    # Project transitions hold SESSION.lock from their idle check through the
    # actual switch. Taking that same lock here closes the check/register race:
    # either this operation is registered first and the switch returns 409, or
    # the switch completes first and this operation captures the new project.
    with SESSION.lock:
        project = SESSION.project
        op_id = next(_operation_seq)
        with _operations_lock:
            _operations[op_id] = project.id
    try:
        yield project
    finally:
        with _operations_lock:
            _operations.pop(op_id, None)


def operation_project_changed(project) -> bool:
    """True if the current project moved out from under a running operation."""
    return project is not SESSION.project


def _save_layers_if_current(project) -> bool:
    """Persist layers only while ``project`` is still the open one.

    Writing unconditionally could lose the completed result, save unrelated
    new-project state, and let process-global drawing state cross projects.
    """
    if operation_project_changed(project):
        return False
    project.save_composition_layers()
    return True

def _composition():
    return SESSION.project.composition

def _composition_has_visible_layers():
    return any(layer.visible for layer in _composition().layers)

def _composed_svg_bytes():
    if not _composition_has_visible_layers():
        return None
    return compose_visible_svg(_composition()).encode()

def _recompose_current_svg():
    composed = _composed_svg_bytes()
    if composed is not None:
        SESSION.current_svg = composed
        SESSION.placement = {'x': 0.0, 'y': 0.0}
    SESSION.composition_dirty = False
    return composed

def _ensure_current_svg():
    """Recompose only if a mutation has marked the composition dirty."""
    if SESSION.composition_dirty:
        _recompose_current_svg()
    return SESSION.current_svg

def _sync_current_svg_from_composition():
    # ponytail: just flag dirty (O(1)). The heavy recompose — parse + serialize
    # every path, plus occlusion line-clipping — is deferred to whoever actually
    # needs the composed SVG (plot / estimate / export) instead of running on
    # every layer toggle, show/hide, or nudge.
    SESSION.composition_dirty = True
    return None

def _replace_selected_composition_layer(svg, name, kind, source):
    layer = replace_selected_layer(
        _composition(),
        svg,
        name=name,
        kind=kind,
        source=source,
    )
    SESSION.project.save_composition_layers()
    _recompose_current_svg()  # workers read SESSION.current_svg right after — recompose now
    return layer

def _set_workflow_layer(svg, name, kind, source):
    """Generate and path finding are separate workflows: never overwrite one with
    the other.

    Reuse the selected layer only when it is on the same side of that divide —
    both generator layers, or both non-generator (image / raster / svg /
    path-finding). Otherwise add a new layer. This keeps the in-place tuning loop
    (re-generate / auto-redraw updates the active layer) while guaranteeing a
    generator never clobbers path-finding/image work, and vice versa.
    """
    comp = _composition()
    selected = comp.selected_layer()
    same_side = selected is not None and (selected.kind == 'generate') == (kind == 'generate')
    if same_side:
        # Generator auto-redraw replaces its own layer constantly — snapshotting
        # that would flood the undo stack; only guard non-generator replacement.
        if kind != 'generate' and selected.svg:
            _push_undo(f'replace “{selected.name}”')
        layer = replace_selected_layer(comp, svg, name=name, kind=kind, source=source)
    else:
        layer = comp.add_layer(svg, name=name, kind=kind, source=source)
    SESSION.project.save_composition_layers()
    _recompose_current_svg()  # workers read SESSION.current_svg right after — recompose now
    return layer

def _composition_payload(project=None):
    project = project if project is not None else SESSION.project
    return project.composition.to_dict(include_svg=True)

def _layer_by_id(layer_id):
    return next((l for l in _composition().layers if l.id == layer_id), None)

def _normalize_display_mode(value):
    mode = str(value or 'pathfinding')
    if mode not in {'raster', 'pathfinding', 'both'}:
        raise ValueError(f'Unknown display mode: {mode!r}')
    return mode

def _normalize_pathfinding_style(value=None):
    data = dict(value or {})
    status = data.get('status') or 'stale'
    if status not in {'clean', 'stale', 'generating', 'error'}:
        status = 'stale'
    return {
        'enabled': bool(data.get('enabled', True)),
        'pfm_id': str(data.get('pfm_id') or SESSION.project.pfm_id),
        'params': dict(data.get('params') or {}),
        'status': status,
        'error': str(data.get('error') or ''),
        'cache': dict(data.get('cache') or {}),
    }

def _mark_layer_style_stale(layer):
    style = _normalize_pathfinding_style(layer.pathfinding_style)
    if style.get('status') == 'clean':
        style['status'] = 'stale'
    layer.pathfinding_style = style

def _mask_outline_path(mask, layer_w, layer_h):
    """Largest contour of a region mask as a `path` mask in layer-local mm, so
    occlusion follows the region's real outline instead of its bounding box."""
    import cv2
    import numpy as np

    arr = np.asarray(mask)
    mh, mw = arr.shape[:2]
    if not mw or not mh:
        return None
    contours, _ = cv2.findContours((arr > 127).astype(np.uint8),
                                   cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    c = cv2.approxPolyDP(c, 0.0015 * cv2.arcLength(c, True), True)
    if len(c) < 3:
        return None
    sx, sy = layer_w / mw, layer_h / mh
    pts = [(round(float(p[0][0]) * sx, 3), round(float(p[0][1]) * sy, 3)) for p in c]
    d = 'M' + ' L'.join(f'{x},{y}' for x, y in pts) + ' Z'
    return {'type': 'path', 'd': d}


def _region_occlusion_mask(region, layer, project=None):
    project = project if project is not None else SESSION.project
    image = project.open_image()
    if image is None:
        return None
    image_w, image_h = image.size
    if not image_w or not image_h or not layer.width or not layer.height:
        return None
    mask = project.open_region_mask(region.id)
    if mask is not None:
        outline = _mask_outline_path(mask, layer.width, layer.height)
        if outline:
            return outline
    bbox = dict(getattr(region, 'bbox_px', None) or {})
    if not bbox and mask is not None:
        bbox = mask_bbox(mask) or {}
    if not bbox:
        return None
    return {
        'type': 'rect',
        'x': round(float(bbox.get('x', 0) or 0) / image_w * layer.width, 4),
        'y': round(float(bbox.get('y', 0) or 0) / image_h * layer.height, 4),
        'width': round(float(bbox.get('width', 0) or 0) / image_w * layer.width, 4),
        'height': round(float(bbox.get('height', 0) or 0) / image_h * layer.height, 4),
    }

def _regions_payload():
    return {
        'regions': [r.to_dict() for r in getattr(SESSION.project, 'regions', [])],
        'selected_region_id': getattr(SESSION.project, 'selected_region_id', None),
    }

# LocalSam2Adapter lives in integrations/sam2.py — it manages model checkpoints,
# downloads and neural-net loading, which is infrastructure rather than routing.

def _get_segmentation_adapter():
    if SESSION.segmentation_adapter is None:
        # The default model comes from server settings; the adapter itself
        # never reads server config.
        SESSION.segmentation_adapter = LocalSam2Adapter(model=cfg.get('sam_model'))
    return SESSION.segmentation_adapter

def _clean_points(value):
    points = []
    for item in value or []:
        try:
            x = float(item['x'])
            y = float(item['y'])
        except (KeyError, TypeError, ValueError):
            continue
        points.append({'x': x, 'y': y})
    return points

def _png_data_url(image):
    buf = io.BytesIO()
    image.save(buf, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')

def _image_from_data_url(value):
    if not isinstance(value, str):
        raise ValueError('mask_png is required')
    raw = value.split(',', 1)[1] if ',' in value else value
    from PIL import Image

    return Image.open(io.BytesIO(base64.b64decode(raw))).convert('L')

def emit(t, **kw):
    evt = {'t': t, **kw}
    try:
        with _subscribers_lock:
            if t in ('proc', 'state'):
                _last_events[t] = evt
            for q in _subscribers:
                try:
                    q.put_nowait(evt)
                except queue.Full:
                    pass
    except Exception:
        pass

def _subscribe_events():
    q = queue.Queue(maxsize=300)
    with _subscribers_lock:
        for key in ('proc', 'state'):
            evt = _last_events.get(key)
            if evt:
                try:
                    q.put_nowait(evt)
                except queue.Full:
                    pass
        _subscribers.add(q)
    return q

def _unsubscribe_events(q):
    with _subscribers_lock:
        _subscribers.discard(q)

def _clear_events_locked():
    for q in _subscribers:
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break

def _clear_events():
    with _subscribers_lock:
        _clear_events_locked()

def _reset_events(*cached_event_types):
    with _subscribers_lock:
        _clear_events_locked()
        for key in cached_event_types:
            _last_events.pop(key, None)

def _clear_last_plot_events():
    with _subscribers_lock:
        _last_events.pop('state', None)

def _clear_last_proc_events():
    with _subscribers_lock:
        _last_events.pop('proc', None)

# ── SVG → polylines ───────────────────────────────────────────────────────────

# Path flattening, reordering and estimation live in plotter/paths.py — pure
# geometry with no Flask import. These thin wrappers bind this module's stop
# event so every existing caller (including tests and profiling/, which pass
# `respect_stop=False`) keeps working unchanged.

def svg_to_polylines(svg_bytes, settings, on_progress=None, respect_stop=True):
    return _paths.svg_to_polylines(
        svg_bytes, settings, on_progress=on_progress,
        stop_event=_stop_event if respect_stop else None)


# Re-exported so existing `server.X` references (tests included) keep resolving.
# Estimation (_estimate_polylines and friends) stayed here: it reads plot
# settings and is only meaningful alongside the job model.
ArcPath = _paths.ArcPath
_reorder = _paths._reorder
_reordering_mode = _paths._reordering_mode
_parse_length = _paths._parse_length
_circle_meta = _paths._circle_meta
_dist = _paths._dist

def _placed_polylines(svg_bytes, settings, on_progress=None, placement=None,
                      respect_stop=True):
    polylines = svg_to_polylines(
        svg_bytes, settings, on_progress=on_progress, respect_stop=respect_stop
    )
    place = SESSION.placement if placement is None else placement
    ox, oy = place.get('x', 0.0), place.get('y', 0.0)
    if ox or oy:
        polylines = [_shift_poly(poly, ox, oy) for poly in polylines]
    return polylines

def _shift_poly(poly, ox, oy):
    pts = [(x + ox, y - oy) for x, y in poly]
    arc = getattr(poly, 'arc', None)
    if arc is None:
        return pts
    shifted = ArcPath(pts)
    shifted.arc = {'cx': arc['cx'] + ox, 'cy': arc['cy'] - oy, 'r': arc['r']}
    return shifted

# ── Parsed-paths cache ───────────────────────────────────────────────────────
# svg_to_polylines (curve flattening) + reordering (nearest / two-opt) is the
# slow part of a plot. Cache the final placed polylines keyed by everything that
# affects them, so resuming or re-plotting the same drawing skips re-parsing.

def _paths_signature(svg_bytes, settings, placement):
    meta = {
        'curve_step_mm': float((settings or {}).get('curve_step_mm', 0.5) or 0.5),
        'reordering': _reordering_mode(settings),
        'merge_tol': round(float((settings or {}).get('merge_tolerance_mm', 0) or 0), 4),
        'px': round(float((placement or {}).get('x', 0.0)), 4),
        'py': round(float((placement or {}).get('y', 0.0)), 4),
    }
    h = hashlib.sha256()
    h.update(svg_bytes)
    h.update(json.dumps(meta, sort_keys=True).encode())
    return h.hexdigest()

def _load_cached_polylines(sig):
    try:
        with open(PLOT_PATHS_CACHE, 'rb') as f:
            data = pickle.load(f)
        if data.get('sig') == sig:
            return data.get('polylines')
    except Exception:
        return None
    return None

def _save_cached_polylines(sig, polylines):
    try:
        tmp = PLOT_PATHS_CACHE.with_suffix('.tmp')
        with open(tmp, 'wb') as f:
            pickle.dump({'sig': sig, 'polylines': polylines}, f, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(PLOT_PATHS_CACHE)
    except Exception:
        pass

def _resolve_polylines(svg_bytes, settings, placement, on_progress=None):
    """Parse the SVG to placed polylines, or reuse the cache when the drawing,
    curve resolution, reordering and placement are unchanged."""
    sig = _paths_signature(svg_bytes, settings, placement)
    cached = _load_cached_polylines(sig)
    if cached is not None:
        emit('log', msg=f'Reusing cached paths ({len(cached)}) — skipped re-parsing.')
        if on_progress:
            on_progress(1, 1)
        return cached
    polylines = _placed_polylines(svg_bytes, settings, on_progress=on_progress,
                                  placement=placement)
    _save_cached_polylines(sig, polylines)
    return polylines

def _polyline_distance(poly):
    return sum(_dist(poly[i - 1], poly[i]) for i in range(1, len(poly)))

def _seconds_for_distance(distance_mm, speed_mm_min):
    speed = float(speed_mm_min or 0)
    if speed <= 0:
        return 0.0
    return float(distance_mm) / speed * 60.0

def _estimate_polylines(polylines, settings):
    copies = max(1, int(settings.get('copies', 1) or 1))
    page_delay = max(0.0, float(settings.get('page_delay', 0) or 0))
    path_count = len(polylines)
    segments = sum(max(0, len(poly) - 1) for poly in polylines)

    draw_distance = 0.0
    travel_distance = 0.0
    pos = (0.0, 0.0)
    for _copy_i in range(copies):
        for poly in polylines:
            if len(poly) < 2:
                continue
            travel_distance += _dist(pos, poly[0])
            draw_distance += _polyline_distance(poly)
            pos = poly[-1]
    if path_count:
        travel_distance += _dist(pos, (0.0, 0.0))

    pen_cycles = path_count * copies
    z_delta = abs(float(settings.get('pen_pos_down', 0)) -
                  float(settings.get('pen_pos_up', 0)))
    pen_move_seconds = pen_cycles * (
        _seconds_for_distance(z_delta, settings.get('pen_rate_lower', 0)) +
        _seconds_for_distance(z_delta, settings.get('pen_rate_raise', 0))
    )
    pen_delay_seconds = pen_cycles * (
        float(settings.get('pen_delay_down', 0) or 0) +
        float(settings.get('pen_delay_up', 0) or 0)
    ) / 1000.0
    pen_seconds = pen_move_seconds + pen_delay_seconds
    draw_seconds = _seconds_for_distance(draw_distance, settings.get('speed_pendown', 0))
    travel_seconds = _seconds_for_distance(travel_distance, settings.get('speed_penup', 0))
    copy_delay_seconds = max(0, copies - 1) * page_delay
    estimated_seconds = draw_seconds + travel_seconds + pen_seconds + copy_delay_seconds

    return {
        'paths': path_count,
        'segments': segments,
        'copies': copies,
        'total_segments': segments * copies,
        'draw_distance_mm': round(draw_distance, 3),
        'travel_distance_mm': round(travel_distance, 3),
        'total_distance_mm': round(draw_distance + travel_distance, 3),
        'pen_cycles': pen_cycles,
        'estimated_seconds': round(estimated_seconds, 3),
        'breakdown': {
            'draw_seconds': round(draw_seconds, 3),
            'travel_seconds': round(travel_seconds, 3),
            'pen_seconds': round(pen_seconds, 3),
            'pen_move_seconds': round(pen_move_seconds, 3),
            'pen_delay_seconds': round(pen_delay_seconds, 3),
            'copy_delay_seconds': round(copy_delay_seconds, 3),
        },
    }

def _plot_progress_payload(done_segments, total_segments, done_shapes, total_shapes,
                           started_at, now=None, estimated_seconds=None):
    now = time.time() if now is None else now
    elapsed = max(0.0, float(now) - float(started_at))
    total_segments = max(0, int(total_segments or 0))
    done_segments = min(total_segments, max(0, int(done_segments or 0)))
    total_shapes = max(0, int(total_shapes or 0))
    done_shapes = min(total_shapes, max(0, int(done_shapes or 0)))
    fraction = (done_segments / total_segments) if total_segments else 0.0

    remaining = None
    if total_segments:
        if done_segments > 0:
            remaining = elapsed * (total_segments - done_segments) / done_segments
        elif estimated_seconds is not None:
            remaining = max(0.0, float(estimated_seconds) - elapsed)

    return {
        'done': done_segments,
        'total': total_segments,
        'segments_remaining': total_segments - done_segments,
        'shapes_done': done_shapes,
        'shapes_total': total_shapes,
        'shapes_remaining': total_shapes - done_shapes,
        'elapsed_seconds': round(elapsed, 3),
        'remaining_seconds': round(remaining, 3) if remaining is not None else None,
        'progress_fraction': round(fraction, 4),
    }

# ── Persistent plot jobs / resume checkpoints ────────────────────────────────

def _now_ms():
    return int(time.time() * 1000)

def _plot_job_svg_bytes(job):
    return base64.b64decode(job.get('svg_b64', '').encode('ascii'))

def _save_plot_job(job):
    job['updated_at'] = _now_ms()
    tmp = PLOT_JOB_PATH.with_suffix(PLOT_JOB_PATH.suffix + '.tmp')
    tmp.write_text(json.dumps(job, indent=2))
    # ponytail: Windows raises PermissionError (WinError 5) on rapid renames when
    # an AV/indexer or concurrent reader briefly holds the target; retry ~200ms so
    # a single transient lock can't abort a plot mid-job.
    for attempt in range(10):
        try:
            tmp.replace(PLOT_JOB_PATH)
            break
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.02)
    return job

def _load_plot_job():
    if not PLOT_JOB_PATH.exists():
        return None
    try:
        return json.loads(PLOT_JOB_PATH.read_text())
    except Exception:
        return None

def _delete_plot_job():
    try:
        PLOT_JOB_PATH.unlink()
    except FileNotFoundError:
        pass

def _pen_order():
    """Enabled pens in list order, as (name, colour) — the multi-pen plot order."""
    try:
        return [(p.name, p.colour) for p in SESSION.project.drawing_set.active()]
    except Exception:
        return []

def _split_svg_pens(svg_bytes):
    """Per-pen split of a composed SVG, ordered by the enabled pen list.

    Returns ``svg_io.split_svg_by_pen``'s list (0/1 entry → not a multi-pen job)."""
    return svg_io.split_svg_by_pen(svg_bytes, _pen_order())

def _create_plot_job(svg_bytes, settings, placement):
    now = _now_ms()
    copies = max(1, int((settings or {}).get('copies', 1) or 1))
    split = _split_svg_pens(svg_bytes)
    job = {
        'id': uuid.uuid4().hex,
        'created_at': now,
        'updated_at': now,
        'status': 'queued',
        'svg_b64': base64.b64encode(svg_bytes).decode('ascii'),
        'settings': dict(settings or {}),
        'placement': {
            'x': float((placement or {}).get('x', 0)),
            'y': float((placement or {}).get('y', 0)),
        },
        'copies': copies,
        'total_paths': 0,
        'total_shapes': 0,
        'total_segments': 0,
        'next_copy': 0,
        'next_pen': 0,
        'next_path': 0,
        'completed_shapes': 0,
        'completed_segments': 0,
    }
    if len(split) > 1:
        # Pen list + order is frozen into the job so resume re-splits identically
        # even if the drawing set changes meanwhile.
        job['pens'] = [{'name': p['name'], 'colour': p['colour'], 'shapes': p['shapes']}
                       for p in split]
    return _save_plot_job(job)

def _checkpoint_plot_job(job, **updates):
    job.update(updates)
    return _save_plot_job(job)

def _plot_thread_alive():
    return bool(_plot_thread and _plot_thread.is_alive())

def _normalised_plot_job(job):
    if not job:
        return None
    if job.get('status') == 'running' and not _plot_thread_alive():
        job['status'] = 'crashed'
        _save_plot_job(job)
    return job

def _plot_job_public(job):
    job = _normalised_plot_job(job)
    if not job:
        return {'exists': False, 'resumable': False}

    total_shapes = max(0, int(job.get('total_shapes', 0) or 0))
    total_segments = max(0, int(job.get('total_segments', 0) or 0))
    completed_shapes = min(total_shapes, max(0, int(job.get('completed_shapes', 0) or 0)))
    completed_segments = min(total_segments, max(0, int(job.get('completed_segments', 0) or 0)))
    status = job.get('status', 'unknown')
    resumable = status in {'queued', 'running', 'stopped', 'error', 'crashed'} and (
        total_shapes == 0 or completed_shapes < total_shapes
    )
    return {
        'exists': True,
        'id': job.get('id'),
        'created_at': job.get('created_at'),
        'updated_at': job.get('updated_at'),
        'status': status,
        'resumable': resumable,
        'copies': int(job.get('copies', 1) or 1),
        'next_copy': int(job.get('next_copy', 0) or 0),
        'next_pen': int(job.get('next_pen', 0) or 0),
        'next_path': int(job.get('next_path', 0) or 0),
        'pens': job.get('pens') or None,
        'total_paths': int(job.get('total_paths', 0) or 0),
        'total_shapes': total_shapes,
        'total_segments': total_segments,
        'completed_shapes': completed_shapes,
        'completed_segments': completed_segments,
        'shapes_remaining': max(0, total_shapes - completed_shapes),
        'segments_remaining': max(0, total_segments - completed_segments),
        'progress_fraction': round((completed_segments / total_segments) if total_segments else 0.0, 4),
    }

# ── Plotter driver ────────────────────────────────────────────────────────────

# ponytail: test-only Grbl stub so plot/manual flows run in e2e without hardware.
# Gated on PLOTTER_FAKE_SERIAL; never touches the real serial path in production.
# Grbl transport (open_serial, PlotterConn, the fake device and the port lock)
# lives in plotter/grbl.py. These bind this module's stop event and event stream
# so existing callers — and the tests that reach for server.X — are unchanged.

SerialBusy = _grbl.SerialBusy
_FakeGrbl = _grbl._FakeGrbl
open_serial = _grbl.open_serial
_serial_lock = _grbl._serial_lock          # same Lock object, not a copy
_FAKE_SERIAL_WRITES = _grbl.FAKE_SERIAL_WRITES  # same list object, so .clear() works
_SERIAL_ACQUIRE_TIMEOUT = _grbl.ACQUIRE_TIMEOUT


def PlotterConn(port, settings):
    """Open the plotter, wired to this server's stop event and log stream."""
    return _grbl.PlotterConn(
        port, settings,
        stop_event=_stop_event,
        log=lambda msg: emit('log', msg=msg),
    )


# ── Plot worker ───────────────────────────────────────────────────────────────

def _plot_worker(job, request_id=None):
    if job.get('pens') and len(job['pens']) > 1:
        return _plot_worker_multipen(job, request_id)
    plotter = None
    done = 0
    w = WideEvent('worker.plot', request_id)
    w.set(resumed=bool(job.get('next_path') or job.get('next_copy')))
    try:
        svg_bytes = _plot_job_svg_bytes(job)
        settings = job.get('settings') or cfg.copy()
        placement = job.get('placement') or {'x': 0.0, 'y': 0.0}
        w.set(port=settings.get('port'))
        _checkpoint_plot_job(job, status='running')

        emit('state', state='parsing')
        emit('log', msg='Parsing SVG…')

        def on_parse_progress(done, total):
            emit('progress', done=done, total=total)

        polylines = _resolve_polylines(svg_bytes, settings, placement,
                                       on_progress=on_parse_progress)
        if not polylines:
            _checkpoint_plot_job(job, status='error', error='No paths found in SVG.')
            emit('state', state='error')
            emit('error', msg='No paths found in SVG.')
            w.emit('error', level=logging.ERROR, error='No paths found in SVG.')
            return

        # Claim the port only once there is something to draw. Parsing a complex
        # drawing takes minutes, and holding an idle connection across it locks
        # out /api/manual for no reason — and, on the no-paths path above, used
        # to open and home the plotter just to close it again. Matches the
        # ordering _plot_worker_multipen already uses.
        emit('state', state='homing')
        plotter = PlotterConn(settings['port'], settings)
        emit('log', msg='Homing…')
        plotter.home()
        plotter.init()
        plotter.pen_up()
        emit('log', msg='Homed.')

        copies = max(1, int(settings.get('copies', 1) or 1))
        segments_by_path = [max(0, len(poly) - 1) for poly in polylines]
        prefix_segments = [0]
        for count in segments_by_path:
            prefix_segments.append(prefix_segments[-1] + count)
        total_per_copy = sum(len(p) - 1 for p in polylines)
        total = total_per_copy * copies
        total_shapes = len(polylines) * copies
        estimate = _estimate_polylines(polylines, settings)
        estimated_seconds = estimate.get('estimated_seconds')
        started_at = time.time()
        total_paths = len(polylines)
        w.set(copies=copies, paths=total_paths, shapes=total_shapes,
              segments=total, est_seconds=estimated_seconds)
        start_copy = max(0, min(copies, int(job.get('next_copy', 0) or 0)))
        start_path = max(0, int(job.get('next_path', 0) or 0))
        if total_paths and start_path >= total_paths:
            start_copy = min(copies, start_copy + start_path // total_paths)
            start_path = start_path % total_paths
        if start_copy >= copies:
            start_path = 0
        done_shapes = min(total_shapes, start_copy * total_paths + start_path)
        done = min(total, start_copy * total_per_copy + prefix_segments[start_path])

        _checkpoint_plot_job(
            job,
            status='running',
            copies=copies,
            total_paths=total_paths,
            total_shapes=total_shapes,
            total_segments=total,
            next_copy=start_copy,
            next_path=start_path,
            completed_shapes=done_shapes,
            completed_segments=done,
        )

        emit('state', state='plotting', total=total, done=done,
             shapes_total=total_shapes, shapes_done=done_shapes,
             estimated_seconds=estimated_seconds)
        emit('progress', phase='plotting',
             **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                      started_at, estimated_seconds=estimated_seconds))
        if done_shapes:
            emit('log', msg=f'Resuming at copy {start_copy + 1}, path {start_path + 1}.')
        emit('log', msg=f'Plotting {len(polylines)} paths, {total_per_copy} segments per copy…')

        for copy_i in range(start_copy, copies):
            if _stop_event.is_set():
                raise RuntimeError('__stopped__')
            path_start = start_path if copy_i == start_copy else 0
            if copy_i > 0 and path_start == 0:
                delay = settings.get('page_delay', 15)
                emit('log', msg=f'Waiting {delay}s before copy {copy_i + 1}…')
                for _ in range(delay * 10):
                    if _stop_event.is_set():
                        raise RuntimeError('__stopped__')
                    time.sleep(0.1)

            for path_i, poly in enumerate(polylines[path_start:], start=path_start):
                if _stop_event.is_set():
                    raise RuntimeError('__stopped__')
                plotter.move(poly[0][0], poly[0][1])
                plotter.pen_down()
                arc = getattr(poly, 'arc', None)
                if arc is not None:
                    # one native G2 instead of len(poly)-1 straight segments
                    plotter.arc(arc['cx'], arc['cy'], arc['r'])
                    done += max(0, len(poly) - 1)
                    emit('progress', phase='plotting',
                         **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                                  started_at, estimated_seconds=estimated_seconds))
                else:
                    for pt in poly[1:]:
                        if _stop_event.is_set():
                            raise RuntimeError('__stopped__')
                        plotter.draw(pt[0], pt[1])
                        done += 1
                        if done % 25 == 0:
                            emit('progress', phase='plotting',
                                 **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                                          started_at, estimated_seconds=estimated_seconds))
                plotter.pen_up()
                next_copy = copy_i
                next_path = path_i + 1
                if next_path >= total_paths:
                    next_copy += 1
                    next_path = 0
                done_shapes = min(total_shapes, next_copy * total_paths + next_path)
                done = min(total, next_copy * total_per_copy + prefix_segments[next_path])
                _checkpoint_plot_job(
                    job,
                    status='running',
                    next_copy=next_copy,
                    next_path=next_path,
                    completed_shapes=done_shapes,
                    completed_segments=done,
                )
                emit('progress', phase='plotting',
                     **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                              started_at, estimated_seconds=estimated_seconds))

        plotter.pen_up()
        emit('log', msg='Returning home…')
        plotter.move(0, 0)
        _checkpoint_plot_job(
            job,
            status='done',
            next_copy=copies,
            next_path=0,
            completed_shapes=total_shapes,
            completed_segments=total,
        )
        emit('state', state='done')
        emit('progress', phase='plotting',
             **_plot_progress_payload(total, total, total_shapes, total_shapes,
                                      started_at, estimated_seconds=estimated_seconds))
        emit('log', msg='Done!')
        w.emit('success', done_segments=total)

    except Exception as exc:
        if _stop_event.is_set() or '__stopped__' in str(exc):
            if job:
                _checkpoint_plot_job(job, status='stopped')
            emit('state', state='idle')
            emit('log', msg='Stopped.')
            w.emit('stopped', done_segments=done)
        else:
            if job:
                _checkpoint_plot_job(job, status='error', error=str(exc))
            emit('state', state='error')
            emit('error', msg=str(exc))
            w.emit('error', level=logging.ERROR, error=str(exc), done_segments=done)
    finally:
        if plotter:
            plotter.close()


def _wait_pen_change(part, pen_i, pen_total, copy_i, copies, reason):
    """Block until the operator confirms the pen swap (or stops). Emits a
    'pen_change' state the UI turns into a modal."""
    _pen_change_event.clear()
    emit('state', state='pen_change', name=part['name'], colour=part['colour'],
         pen_index=pen_i, pen_total=pen_total, copy_index=copy_i, copies=copies,
         reason=reason)
    emit('log', msg=f"Load pen {part['name']} (pen {pen_i + 1} of {pen_total})"
                    + (f", new sheet for copy {copy_i + 1}" if reason == 'new_sheet' else '')
                    + '…')
    while not _pen_change_event.is_set():
        if _stop_event.is_set():
            raise RuntimeError('__stopped__')
        _pen_change_event.wait(0.1)


def _plot_worker_multipen(job, request_id=None):
    """Plot a multi-pen drawing one pen at a time: re-home before each pen, and
    block on a change-pen prompt between pens. Nesting is all-pens-per-copy
    (finish a copy across its pens, swapping between each, then the next copy)."""
    plotter = None
    done = 0
    w = WideEvent('worker.plot', request_id)
    resumed = bool(job.get('next_path') or job.get('next_pen') or job.get('next_copy'))
    w.set(resumed=resumed, multipen=True)
    try:
        svg_bytes = _plot_job_svg_bytes(job)
        settings = job.get('settings') or cfg.copy()
        placement = job.get('placement') or {'x': 0.0, 'y': 0.0}
        w.set(port=settings.get('port'))
        _checkpoint_plot_job(job, status='running')

        emit('state', state='parsing')
        emit('log', msg='Parsing SVG per pen…')
        order = [(p['name'], p.get('colour', '#000000')) for p in job['pens']]
        parts = svg_io.split_svg_by_pen(svg_bytes, order)
        if len(parts) <= 1:
            # SVG no longer splits (drawing changed) — fall back to single-pen.
            job.pop('pens', None)
            return _plot_worker(job, request_id)

        pen_total = len(parts)
        pen_polys = []
        for part in parts:
            if _stop_event.is_set():
                raise RuntimeError('__stopped__')
            pen_polys.append(_placed_polylines(
                part['svg'].encode('utf-8'), settings, placement=placement))
        pen_seg = [sum(max(0, len(p) - 1) for p in polys) for polys in pen_polys]
        pen_paths = [len(polys) for polys in pen_polys]

        copies = max(1, int(settings.get('copies', 1) or 1))
        per_copy_paths = sum(pen_paths)
        per_copy_segments = sum(pen_seg)
        total_paths = per_copy_paths * copies
        total = per_copy_segments * copies
        total_shapes = total_paths

        all_polys = [p for polys in pen_polys for p in polys]
        if not all_polys:
            _checkpoint_plot_job(job, status='error', error='No paths found in SVG.')
            emit('state', state='error')
            emit('error', msg='No paths found in SVG.')
            w.emit('error', level=logging.ERROR, error='No paths found in SVG.')
            return
        estimated_seconds = _estimate_polylines(all_polys, settings).get('estimated_seconds')

        def completed_at(copy_i, pen_i, path_i):
            shapes = copy_i * per_copy_paths + sum(pen_paths[:pen_i]) + path_i
            segs = (copy_i * per_copy_segments + sum(pen_seg[:pen_i])
                    + sum(max(0, len(p) - 1) for p in pen_polys[pen_i][:path_i]))
            return min(total_shapes, shapes), min(total, segs)

        start_copy = max(0, min(copies, int(job.get('next_copy', 0) or 0)))
        start_pen = max(0, min(pen_total - 1, int(job.get('next_pen', 0) or 0)))
        start_path = max(0, int(job.get('next_path', 0) or 0))
        if start_copy >= copies:
            start_pen, start_path = 0, 0
            done_shapes, done = total_shapes, total
        else:
            done_shapes, done = completed_at(start_copy, start_pen, start_path)

        started_at = time.time()
        w.set(copies=copies, paths=total_paths, shapes=total_shapes,
              segments=total, est_seconds=estimated_seconds, pens=pen_total)

        _checkpoint_plot_job(
            job, status='running', copies=copies, total_paths=total_paths,
            total_shapes=total_shapes, total_segments=total,
            next_copy=start_copy, next_pen=start_pen, next_path=start_path,
            completed_shapes=done_shapes, completed_segments=done)

        emit('state', state='plotting', total=total, done=done,
             shapes_total=total_shapes, shapes_done=done_shapes,
             estimated_seconds=estimated_seconds)
        emit('progress', phase='plotting',
             **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                      started_at, estimated_seconds=estimated_seconds))
        emit('log', msg=f'Plotting {pen_total} pens, {total_paths} paths…')

        plotter = PlotterConn(settings['port'], settings)
        first_action = True
        for copy_i in range(start_copy, copies):
            if _stop_event.is_set():
                raise RuntimeError('__stopped__')
            pen_start = start_pen if copy_i == start_copy else 0
            for pen_i in range(pen_start, pen_total):
                if _stop_event.is_set():
                    raise RuntimeError('__stopped__')
                path_start = (start_path if (copy_i == start_copy and pen_i == pen_start)
                              else 0)
                # Prompt before every pen except the first drawn action of a fresh
                # job. On resume the loaded pen is unknown, so prompt then too.
                if not (first_action and not resumed):
                    reason = 'new_sheet' if (pen_i == 0 and copy_i > 0) else 'swap'
                    _wait_pen_change(parts[pen_i], pen_i, pen_total, copy_i, copies, reason)
                first_action = False

                emit('state', state='homing')
                emit('log', msg=f"Homing for pen {parts[pen_i]['name']}…")
                plotter.home()
                plotter.init()
                plotter.pen_up()
                emit('state', state='plotting')

                polys = pen_polys[pen_i]
                for path_i in range(path_start, len(polys)):
                    if _stop_event.is_set():
                        raise RuntimeError('__stopped__')
                    poly = polys[path_i]
                    plotter.move(poly[0][0], poly[0][1])
                    plotter.pen_down()
                    arc = getattr(poly, 'arc', None)
                    if arc is not None:
                        plotter.arc(arc['cx'], arc['cy'], arc['r'])
                        done += max(0, len(poly) - 1)
                        emit('progress', phase='plotting',
                             **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                                      started_at, estimated_seconds=estimated_seconds))
                    else:
                        for pt in poly[1:]:
                            if _stop_event.is_set():
                                raise RuntimeError('__stopped__')
                            plotter.draw(pt[0], pt[1])
                            done += 1
                            if done % 25 == 0:
                                emit('progress', phase='plotting',
                                     **_plot_progress_payload(done, total, done_shapes,
                                                              total_shapes, started_at,
                                                              estimated_seconds=estimated_seconds))
                    plotter.pen_up()
                    # Advance the (copy, pen, path) cursor to the next position.
                    ncopy, npen, npath = copy_i, pen_i, path_i + 1
                    if npath >= pen_paths[pen_i]:
                        npath, npen = 0, pen_i + 1
                        if npen >= pen_total:
                            npen, ncopy = 0, copy_i + 1
                    done_shapes, done = completed_at(ncopy, npen, npath)
                    _checkpoint_plot_job(
                        job, status='running', next_copy=ncopy, next_pen=npen,
                        next_path=npath, completed_shapes=done_shapes,
                        completed_segments=done)
                    emit('progress', phase='plotting',
                         **_plot_progress_payload(done, total, done_shapes, total_shapes,
                                                  started_at, estimated_seconds=estimated_seconds))

        plotter.pen_up()
        emit('log', msg='Returning home…')
        plotter.move(0, 0)
        _checkpoint_plot_job(job, status='done', next_copy=copies, next_pen=0,
                             next_path=0, completed_shapes=total_shapes,
                             completed_segments=total)
        emit('state', state='done')
        emit('progress', phase='plotting',
             **_plot_progress_payload(total, total, total_shapes, total_shapes,
                                      started_at, estimated_seconds=estimated_seconds))
        emit('log', msg='Done!')
        w.emit('success', done_segments=total)

    except Exception as exc:
        if _stop_event.is_set() or '__stopped__' in str(exc):
            if job:
                _checkpoint_plot_job(job, status='stopped')
            emit('state', state='idle')
            emit('log', msg='Stopped.')
            w.emit('stopped', done_segments=done)
        else:
            if job:
                _checkpoint_plot_job(job, status='error', error=str(exc))
            emit('state', state='error')
            emit('error', msg=str(exc))
            w.emit('error', level=logging.ERROR, error=str(exc), done_segments=done)
    finally:
        if plotter:
            plotter.close()

# ── Routes ────────────────────────────────────────────────────────────────────

SPA_DIR = Path(__file__).resolve().parent / 'static' / 'app'

_FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#1a1a1c"/>'
    '<circle cx="16" cy="16" r="9" fill="none" stroke="#2e8bff" stroke-width="2"/>'
    '<circle cx="16" cy="16" r="2.4" fill="#2e8bff"/>'
    '<path d="M16 3v5M16 24v5M3 16h5M24 16h5" stroke="#2e8bff" stroke-width="2" stroke-linecap="round"/>'
    '</svg>'
)

@routes.route('/favicon.ico')
def favicon():
    return Response(_FAVICON, mimetype='image/svg+xml',
                   headers={'Cache-Control': 'max-age=86400'})

@routes.route('/')
def index():
    spa = SPA_DIR / 'index.html'
    if spa.exists():
        return send_file(spa)
    # The 725-line Jinja fallback client that used to live here is gone. It was
    # superseded by the Svelte SPA (which is committed prebuilt, so it is always
    # present in a real install), and it was the last reader of the removed
    # paper_width/paper_height settings. A missing SPA now means a broken build,
    # and should say so rather than silently serve a different application.
    return Response(
        'PlotterForge UI is not built. Run the setup script for your OS, or '
        '`cd frontend && npm run build`.',
        status=503, mimetype='text/plain')

@routes.route('/api/upload', methods=['POST'])
def upload():
    f = request.files.get('file')
    if not f:
        return jsonify(error='No file'), 400
    if not f.filename.lower().endswith('.svg'):
        return jsonify(error='SVG files only'), 400
    svg = f.read().decode('utf-8', 'replace')
    _replace_selected_composition_layer(
        svg,
        f.filename,
        'svg',
        {'filename': f.filename},
    )
    return jsonify(
        name=f.filename,
        composition=_composition_payload(),
    )

# ── Cavalry live bridge ─────────────────────────────────────────────────────────
# At most one cavalry layer is "live" (the capture target). A new Cavalry script
# session (new script window = new session id) may not silently overwrite an
# existing layer: the frame is parked here until the user decides in the app —
# continue on the existing layer, start a new one, or ignore the session.

def _cavalry_layers(comp):
    return [l for l in comp.layers if l.source.get('bridge') == 'cavalry']

def _cavalry_live_layer(comp):
    return next((l for l in _cavalry_layers(comp) if l.source.get('live')), None)

def _cavalry_apply(layer, svg):
    # Update in place: keep x/y/scale, selection, AND the user's crop/mask so a
    # live capture stays masked/cropped across every frame. normalize_svg_to_page
    # can nudge the layer size frame-to-frame (letterbox fit of a changing
    # viewBox); clearing crop/mask on any size change wiped the mask every frame,
    # so a live layer could never keep one — the plot then ran unmasked while a
    # preview snapped during the brief masked window looked correct. Crop/mask are
    # layer-local mm and stay meaningful as the scene animates, so preserve them.
    layer.width, layer.height = parse_svg_size_mm(svg)
    layer.svg = svg

def _cavalry_arm(comp, layer):
    for other in _cavalry_layers(comp):
        other.source['live'] = other is layer

@routes.route('/api/cavalry', methods=['POST'])
def cavalry_bridge():
    """Live bridge: Cavalry posts the current frame's SVG on scene changes.

    Cheap by design — store + dirty-flag + SSE emit; the heavy recompose stays
    deferred to plot/estimate/export like every other layer mutation.
    """
    raw = request.get_data(as_text=True)
    if '<svg' not in raw:
        return jsonify(error='Body must be an SVG document'), 400
    comp = _composition()
    try:
        svg = normalize_svg_to_page(raw, comp.page)
    except ET.ParseError as exc:
        return jsonify(error=f'Unparseable SVG: {exc}'), 400
    session = request.headers.get('X-Cavalry-Session') or 'unknown'
    layer = _cavalry_live_layer(comp)
    if layer is not None and layer.source.get('session') in (None, session):
        # session None = layer just armed via ＋ Cavalry: adopt the first poster.
        layer.source['session'] = session
        _cavalry_apply(layer, svg)
        SESSION.project.save_composition_layers()
        _sync_current_svg_from_composition()
        emit('cavalry', session=session)
        return jsonify(ok=True, layer_id=layer.id)
    # New Cavalry session (or no capture layer): park the frame (latest wins)
    # and ask the user. Re-emit on every post so a freshly opened SPA still
    # gets the prompt; dismissed sessions stay silent.
    SESSION.cavalry_pending = {'session': session, 'svg': svg}
    if session != SESSION.cavalry_dismissed:
        target = layer or next(reversed(_cavalry_layers(comp)), None)
        emit('cavalry_session', session=session,
             layer_id=target.id if target else None,
             layer_name=target.name if target else None)
    return jsonify(pending=True), 202

@routes.route('/api/cavalry/session', methods=['POST'])
def cavalry_session():
    """User's answer to the reconnect prompt: continue / new layer / ignore."""
    action = (request.json or {}).get('action')
    if action not in ('new', 'continue', 'dismiss'):
        return jsonify(error='action must be new, continue, or dismiss'), 400
    if SESSION.cavalry_pending is None:
        return jsonify(error='No pending Cavalry session'), 409
    comp = _composition()
    session, svg = SESSION.cavalry_pending['session'], SESSION.cavalry_pending['svg']
    if action == 'dismiss':
        SESSION.cavalry_dismissed = session
        SESSION.cavalry_pending = None
        return jsonify(ok=True)
    if action == 'new':
        layer = comp.add_layer(
            svg, name=f'Cavalry {len(_cavalry_layers(comp)) + 1}', kind='svg',
            source={'bridge': 'cavalry', 'live': True, 'session': session},
        )
    else:  # continue
        layer = _cavalry_live_layer(comp) or next(reversed(_cavalry_layers(comp)), None)
        if layer is None:
            return jsonify(error='No Cavalry layer to continue on'), 409
        layer.source.update(live=True, session=session)
        _cavalry_apply(layer, svg)
    _cavalry_arm(comp, layer)
    SESSION.cavalry_pending = None
    SESSION.cavalry_dismissed = None
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    emit('cavalry', session=layer.source.get('session'))
    return jsonify(ok=True, layer_id=layer.id, composition=_composition_payload())

@routes.route('/api/cavalry/reconnect', methods=['POST'])
def cavalry_reconnect():
    """Re-arm a Cavalry layer as the live capture target, even after the user
    dismissed its session. Clears the dismissal and unbinds the session so the
    next incoming frame (from whatever script is posting) binds to this layer;
    if a frame is already parked, adopt it immediately."""
    layer_id = (request.json or {}).get('layer_id')
    comp = _composition()
    layer = next((l for l in _cavalry_layers(comp) if l.id == layer_id), None)
    if layer is None:
        return jsonify(error='No such Cavalry layer'), 404
    SESSION.cavalry_dismissed = None
    layer.source.update(live=True, session=None)
    _cavalry_arm(comp, layer)
    captured = False
    if SESSION.cavalry_pending is not None:
        # A dismissed session may still be posting — adopt its latest frame now.
        layer.source['session'] = SESSION.cavalry_pending['session']
        _cavalry_apply(layer, SESSION.cavalry_pending['svg'])
        SESSION.cavalry_pending = None
        captured = True
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    emit('cavalry', session=layer.source.get('session'))
    # captured=True → a frame was waiting and is now live; False → armed and
    # waiting for the next Cavalry post (nothing was buffered).
    return jsonify(ok=True, layer_id=layer.id, captured=captured,
                   composition=_composition_payload())

@routes.route('/api/placement', methods=['POST'])
def placement_route():
    data = request.json or {}
    SESSION.placement = {
        'x': float(data.get('x', 0)),
        'y': float(data.get('y', 0)),
    }
    return jsonify(ok=True)

@routes.route('/api/plot/estimate')
def plot_estimate():
    _ensure_current_svg()
    if SESSION.current_svg is None:
        return jsonify(error='No SVG loaded'), 400
    try:
        settings = cfg.copy()
        polylines = _placed_polylines(
            SESSION.current_svg, settings, placement={'x': 0.0, 'y': 0.0}, respect_stop=False
        )
        if not polylines:
            return jsonify(error='No paths found in SVG.'), 400
        return jsonify(ok=True, **_estimate_polylines(polylines, settings))
    except Exception as exc:
        return jsonify(error=str(exc)), 500

@routes.route('/api/plot/job')
def plot_job_route():
    return jsonify(_plot_job_public(_load_plot_job()))

@routes.route('/api/plot/pens')
def plot_pens_route():
    """Pens detected in the current drawing, in plot order, for the pre-plot
    confirm window. ``multi`` is True only when >1 pen has paths."""
    _ensure_current_svg()
    if SESSION.current_svg is None:
        return jsonify(error='No SVG loaded'), 400
    split = _split_svg_pens(SESSION.current_svg)
    pens = [{'name': p['name'], 'colour': p['colour'], 'shapes': p['shapes']}
            for p in split]
    return jsonify(ok=True, multi=len(pens) > 1, pens=pens)

@routes.route('/api/plot/preview-paths')
def plot_preview_paths():
    """Ordered polylines (plot order) for the preview emulator, per pen.

    Mirrors /api/plot/estimate: fixed placement + respect_stop=False dodges the
    stale-_stop_event bug. No timing here — the client retimes from settings so
    speed changes don't need a round trip. Coords in mm, machine convention
    (Y negative = down), rounded to 2 decimals."""
    _ensure_current_svg()
    if SESSION.current_svg is None:
        return jsonify(error='No SVG loaded'), 400
    try:
        settings = cfg.copy()
        split = _split_svg_pens(SESSION.current_svg)
        # Mirror _create_plot_job exactly: only a >1-pen drawing plots per pen.
        # A single-pen drawing plots the whole composed SVG — where crop/mask are
        # already baked into geometry — so preview geometry matches what actually
        # plots. Report the matched pen's name/colour (not a synthetic 'Pen') so
        # the emulator legend shows the real pen.
        if len(split) > 1:
            entries = [(p['name'], p['colour'], p['svg'].encode('utf-8'))
                       for p in split]
        elif split:
            entries = [(split[0]['name'], split[0]['colour'], SESSION.current_svg)]
        else:
            entries = [('Pen', '#000000', SESSION.current_svg)]
        pens = []
        found_any = False
        for name, colour, svg_bytes in entries:
            polylines = _placed_polylines(
                svg_bytes, settings, placement={'x': 0.0, 'y': 0.0},
                respect_stop=False,
            )
            paths = []
            for poly in polylines:
                if len(poly) < 2:
                    continue
                flat = []
                for x, y in poly:
                    flat.append(round(float(x), 2))
                    flat.append(round(float(y), 2))
                paths.append(flat)
            if paths:
                found_any = True
            pens.append({'name': name, 'colour': colour, 'paths': paths})
        if not found_any:
            return jsonify(error='No paths found in SVG.'), 400
        return jsonify(ok=True, pens=pens)
    except Exception as exc:
        return jsonify(error=str(exc)), 500

@routes.route('/api/plot/confirm-pen', methods=['POST'])
def confirm_pen_route():
    """Operator confirmed the pen swap — unblock the waiting multi-pen worker."""
    _pen_change_event.set()
    return jsonify(ok=True)

@routes.route('/api/plot', methods=['POST'])
def plot():
    global _plot_thread, _stop_event
    with SESSION.lock:
        _ensure_current_svg()
        if SESSION.current_svg is None:
            return jsonify(error='No SVG loaded'), 400
        if _plot_thread and _plot_thread.is_alive():
            return jsonify(error='Already plotting'), 400
        _reset_events('state')
        _stop_event.clear()
        _pen_change_event.clear()
        job = _create_plot_job(SESSION.current_svg, cfg.copy(), {'x': 0.0, 'y': 0.0})
        _plot_thread = threading.Thread(
            target=_plot_worker, args=(job, g.request_id), daemon=True
        )
        _plot_thread.start()
        return jsonify(ok=True, job=_plot_job_public(job))

@routes.route('/api/plot/resume', methods=['POST'])
def resume_plot():
    global _plot_thread, _stop_event
    with SESSION.lock:
        job = _normalised_plot_job(_load_plot_job())
        public = _plot_job_public(job)
        if not public.get('exists'):
            return jsonify(error='No saved plot job'), 404
        if not public.get('resumable'):
            return jsonify(error='Saved plot job is not resumable'), 400
        if _plot_thread and _plot_thread.is_alive():
            return jsonify(error='Already plotting'), 400
        _reset_events('state')
        _stop_event.clear()
        _pen_change_event.clear()
        _plot_thread = threading.Thread(
            target=_plot_worker, args=(job, g.request_id), daemon=True
        )
        _plot_thread.start()
        return jsonify(ok=True, job=_plot_job_public(job))

@routes.route('/api/plot/discard', methods=['POST'])
def discard_plot_job():
    if _plot_thread and _plot_thread.is_alive():
        return jsonify(error='Cannot discard while plotting'), 400
    _delete_plot_job()
    return jsonify(ok=True)

@routes.route('/api/stop', methods=['POST'])
def stop_plot():
    _stop_event.set()
    emit('state', state='idle')
    emit('log', msg='Stopped by user.')
    return jsonify(ok=True)

@routes.route('/api/stream')
def stream():
    def generate():
        q = _subscribe_events()
        try:
            while True:
                try:
                    evt = q.get(timeout=15)
                    yield f"data: {json.dumps(evt)}\n\n"
                except queue.Empty:
                    yield 'data: {"t":"ping"}\n\n'
        finally:
            _unsubscribe_events(q)
    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )

# ── Projects ────────────────────────────────────────────────────────────────

project_routes = create_project_routes(
    ProjectRouteDeps(
        session=SESSION,
        project_store=project_mod,
        project_public=_project_public,
        transition_blocked=_project_transition_blocked,
        switch_project=_switch_project,
    )
)

@routes.route('/api/composition')
def api_composition():
    _sync_current_svg_from_composition()
    return jsonify(
        composition=_composition_payload(),
    )

@routes.route('/api/composition/layers/<layer_id>', methods=['PATCH'])
def api_composition_layer(layer_id):
    data = request.json or {}
    layer = _layer_by_id(layer_id)
    if not layer:
        return jsonify(error='Unknown layer'), 404
    if 'name' in data:
        layer.name = str(data['name'])
    if 'visible' in data:
        layer.visible = bool(data['visible'])
    if 'x' in data:
        layer.x = float(data['x'])
    if 'y' in data:
        layer.y = float(data['y'])
    if 'scale' in data:
        layer.scale = max(0.01, float(data['scale']))
    if 'rotation' in data:
        layer.rotation = float(data['rotation'] or 0) % 360.0
    if 'crop' in data:
        layer.crop = _validate_crop(data['crop'])
    if 'mask' in data:
        layer.mask = _validate_mask(data['mask'])
    if 'region_id' in data:
        region_id = data.get('region_id') or None
        if region_id and SESSION.project.get_region(region_id) is None:
            return jsonify(error='Unknown region'), 404
        layer.region_id = region_id
        region = SESSION.project.get_region(region_id)
        layer.occlusion_mask = _region_occlusion_mask(region, layer) if region else None
        _mark_layer_style_stale(layer)
    if 'display_mode' in data:
        try:
            layer.display_mode = _normalize_display_mode(data.get('display_mode'))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
    if 'occlude_below' in data:
        layer.occlude_below = bool(data.get('occlude_below'))
    if 'occlusion_mode' in data:
        layer.occlusion_mode = 'strokes' if data.get('occlusion_mode') == 'strokes' else 'mask'
    if 'occlusion_mask' in data:
        layer.occlusion_mask = _validate_mask(data['occlusion_mask'])
    if 'pathfinding_style' in data:
        before = json.dumps(layer.pathfinding_style or {}, sort_keys=True)
        style = _normalize_pathfinding_style(layer.pathfinding_style)
        style.update(dict(data.get('pathfinding_style') or {}))
        style = _normalize_pathfinding_style(style)
        after = json.dumps(style, sort_keys=True)
        if after != before and 'status' not in (data.get('pathfinding_style') or {}):
            style['status'] = 'stale'
        layer.pathfinding_style = style
    if data.get('selected'):
        _composition().selected_layer_id = layer.id
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(
        ok=True,
        composition=_composition_payload(),
    )


def _validate_crop(value):
    if not value:
        return None
    return {k: float(value[k]) for k in ('x', 'y', 'width', 'height')}


def _validate_mask(value):
    if not value:
        return None
    kind = value.get('type')
    if kind == 'rect':
        return {'type': 'rect', **{k: float(value[k]) for k in ('x', 'y', 'width', 'height')}}
    if kind == 'ellipse':
        return {'type': 'ellipse', **{k: float(value[k]) for k in ('cx', 'cy', 'rx', 'ry')}}
    if kind == 'path':
        return {'type': 'path', 'd': str(value.get('d') or '')}
    raise ValueError(f'Unknown mask type: {kind!r}')


@routes.route('/api/composition/layers/<layer_id>/crop-to-content', methods=['POST'])
def api_crop_to_content(layer_id):
    from engine.layer_clip import layer_content_bbox
    layer = next((l for l in _composition().layers if l.id == layer_id), None)
    if not layer:
        return jsonify(error='Unknown layer'), 404
    box = layer_content_bbox(layer.svg)
    if not box:
        return jsonify(error='Layer has no content to crop'), 400
    x0, y0, x1, y1 = box
    x0 = max(0.0, x0)
    y0 = max(0.0, y0)
    x1 = min(float(layer.width), x1)
    y1 = min(float(layer.height), y1)
    layer.crop = {'x': x0, 'y': y0, 'width': max(0.0, x1 - x0), 'height': max(0.0, y1 - y0)}
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(ok=True, composition=_composition_payload())

@routes.route('/api/composition/layers/<layer_id>/duplicate', methods=['POST'])
def api_duplicate_layer(layer_id):
    layer = _composition().duplicate_layer(layer_id)
    if not layer:
        return jsonify(error='Unknown layer'), 404
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(
        ok=True,
        composition=_composition_payload(),
    )

@routes.route('/api/composition/new-layer', methods=['POST'])
def api_new_layer():
    # Clear the selection so the next generate / pathfinding / upload creates a
    # fresh layer instead of replacing the current one.
    _composition().selected_layer_id = None
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(ok=True, composition=_composition_payload())

@routes.route('/api/composition/add-layer', methods=['POST'])
def api_add_layer():
    # Create a real, selectable empty path-finding layer the size of the page.
    # The floating Path Finding window then fills it via /pathfinding/generate.
    data = request.json or {}
    comp = _composition()
    page = comp.page or {}
    w = float(page.get('width') or 297)
    h = float(page.get('height') or 420)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" '
        f'height="{h}mm" viewBox="0 0 {w} {h}"></svg>'
    )
    name = (data.get('name') or '').strip() or f'Layer {len(comp.layers) + 1}'
    layer = comp.add_layer(svg, name, 'pathfinding', {})
    region_id = data.get('region_id') or None
    if region_id and SESSION.project.get_region(region_id):
        layer.region_id = region_id
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(ok=True, composition=_composition_payload())

@routes.route('/api/composition/cavalry-layer', methods=['POST'])
def api_add_cavalry_layer():
    # Armed capture layer: adopts the first Cavalry session that posts. If a
    # frame is already parked (user clicked ＋ instead of answering the
    # reconnect prompt), bind and show it immediately.
    comp = _composition()
    page = comp.page or {}
    w = float(page.get('width') or 297)
    h = float(page.get('height') or 420)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" '
        f'height="{h}mm" viewBox="0 0 {w} {h}"></svg>'
    )
    layer = comp.add_layer(
        svg, f'Cavalry {len(_cavalry_layers(comp)) + 1}', 'svg',
        {'bridge': 'cavalry', 'live': True, 'session': None},
    )
    _cavalry_arm(comp, layer)
    if SESSION.cavalry_pending is not None:
        layer.source['session'] = SESSION.cavalry_pending['session']
        _cavalry_apply(layer, SESSION.cavalry_pending['svg'])
        SESSION.cavalry_pending = None
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(ok=True, composition=_composition_payload())

# ── composition undo ─────────────────────────────────────────────────────────
# Per-project stack of composition snapshots taken just before destructive
# operations (layer delete, regenerate-overwrite, generator replace). Kept in
# memory only — it protects against slips during a session, not history.
_UNDO_MAX = 10

def _push_undo(label):
    try:
        stack = SESSION.undo_stacks.setdefault(SESSION.project.id, [])
        stack.append({'label': label,
                      'composition': _composition().to_dict(include_svg=True)})
        del stack[:-_UNDO_MAX]
    except Exception:   # snapshots are best-effort; never block the operation
        pass

@routes.route('/api/composition/undo', methods=['POST'])
def api_composition_undo():
    stack = SESSION.undo_stacks.get(SESSION.project.id) or []
    if not stack:
        return jsonify(error='Nothing to undo'), 400
    snap = stack.pop()
    SESSION.project.composition = Composition.from_dict(snap['composition'])
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(ok=True, undone=snap['label'], composition=_composition_payload())

@routes.route('/api/composition/layers/<layer_id>', methods=['DELETE'])
def api_delete_layer(layer_id):
    layer = next((l for l in _composition().layers if l.id == layer_id), None)
    if layer is not None:
        _push_undo(f'delete “{layer.name}”')
    if not _composition().delete_layer(layer_id):
        return jsonify(error='Unknown layer'), 404
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(
        ok=True,
        composition=_composition_payload(),
    )

@routes.route('/api/composition/layers/<layer_id>/move', methods=['POST'])
def api_move_layer(layer_id):
    direction = int((request.json or {}).get('direction', 0))
    if not _composition().move_layer(layer_id, direction):
        return jsonify(error='Cannot move layer'), 400
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    return jsonify(
        ok=True,
        composition=_composition_payload(),
    )

@routes.route('/api/composition/layers/<layer_id>/raster')
def api_composition_layer_raster(layer_id):
    layer = _layer_by_id(layer_id)
    if not layer:
        return jsonify(error='Unknown layer'), 404
    if layer.kind == 'raster' and layer.image_path:
        # Raster layers own their image: serve it raw (uncropped); the layer
        # transform positions it in the viewport.
        path = SESSION.project.dir / layer.image_path
        if not path.exists():
            return jsonify(error='Layer image missing'), 404
        return send_file(path)
    region_id = layer.region_id or (layer.source or {}).get('region_id')
    image = SESSION.project.open_region_image(region_id) if region_id else SESSION.project.open_image()
    if image is None:
        return jsonify(error='No region image available'), 404
    # Match what pathfinding analysed (area.prepare_image), so the displayed
    # raster lines up with the generated paths instead of being stretched to a
    # different aspect ratio. ponytail: reuses prepare_image, no separate path.
    image = SESSION.project.area.prepare_image(image)
    buf = io.BytesIO()
    image.convert('RGBA').save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png')

def _layer_drawing_area(layer, project=None):
    """A synthetic DrawingArea matching a raster layer's own content size, so a
    PFM generates in layer-local mm: strokes then move/scale/rotate with the
    image via the layer transform, and the source is never cropped. Dividing
    the pen width by the layer scale keeps stroke density correct on the page
    after the transform is applied."""
    base = (project if project is not None else SESSION.project).area
    w = max(1.0, float(layer.width or 1.0))
    h = max(1.0, float(layer.height or 1.0))
    s = max(0.01, float(layer.scale or 1.0))
    return DrawingArea(
        units='mm', width=w, height=h,
        orientation='landscape' if w > h else 'portrait',
        scaling_mode='stretch',  # layer w/h keep the image aspect: identity fit
        rescale_to_pen_width=base.rescale_to_pen_width,
        rescale_mode=base.rescale_mode,
        pen_width_mm=max(0.05, base.pen_width_mm) / s,
        canvas_colour=base.canvas_colour,
        background_colour=base.background_colour,
        clipping=base.clipping,
    )


def _generate_pathfinding_for_layer(layer, data, wide=None, project=None):
    """Run a PFM for one composition layer.

    ``project`` is captured once by the caller and used throughout instead of
    re-reading the ``SESSION.project`` global. This function can run for minutes, and
    it previously re-read the global a dozen times: a project switch part way
    through meant it finished against a layer from the old project while
    reading settings from, and saving into, the new one.
    """
    project = project if project is not None else SESSION.project
    is_raster_layer = layer.kind == 'raster' and bool(layer.image_path)
    if not is_raster_layer and (
            project.image_path is None or not project.image_path.exists()):
        return None, ('No image loaded', 400)
    style = _normalize_pathfinding_style(layer.pathfinding_style)
    pfm_id = data.get('pfm_id') or style.get('pfm_id') or project.pfm_id
    if pfm_id not in REGISTRY:
        return None, ('Unknown PFM', 400)
    # When the request carries a region_id key (the UI always does), honour it
    # verbatim — including an explicit null meaning "whole image". Only fall back
    # to the layer's stored region when the key is absent, so switching a layer
    # back to the whole image actually takes effect instead of re-using the old
    # region from layer.source.
    if 'region_id' in data:
        region_id = data.get('region_id') or None
    else:
        region_id = layer.region_id or (layer.source or {}).get('region_id')
    if is_raster_layer:
        region_id = None  # regions are masks on the project source image
    region = project.get_region(region_id) if region_id else None
    if region_id and region is None:
        return None, (f'Unknown region {region_id!r}', 404)
    _area_from(data.get('area'), project=project)
    _drawing_set_from(data.get('drawing_set'), project=project)
    pfm = get_pfm(pfm_id)
    raw_params = data.get('params') or style.get('params') or {}
    params = validate(pfm.params, raw_params)
    # Field bindings are a non-scalar sidecar that validate() strips; re-attach
    # the normalized copy so they persist and round-trip to the UI.
    field_bindings = fields.normalize_bindings(
        (raw_params or {}).get('field_bindings'), pfm.params)
    if field_bindings:
        params['field_bindings'] = field_bindings
    seed = int(data.get('seed', params.get('seed', 0)) or 0)
    if wide is not None:
        wide.set(pfm_id=pfm_id, region_id=region_id or '-', seed=seed,
                 params=_params_summary(params), backend=accel.backend_name())
    # No region -> the effect runs on the whole layer image.
    if is_raster_layer:
        img = project.open_layer_image(layer)
        gen_area = _layer_drawing_area(layer, project)
    else:
        img = project.open_region_image(region_id) if region else project.open_image()
        gen_area = project.area
    if img is None:
        return None, ('No image available', 404)
    draft = bool(data.get('draft'))
    if layer.svg and not draft:
        _push_undo(f'regenerate “{layer.name}”')
    layer.pathfinding_style = {
        **style,
        'enabled': bool(data.get('enabled', style.get('enabled', True))),
        'pfm_id': pfm_id,
        'params': params,
        'status': 'generating',
        'error': '',
    }
    on_progress = wide.wrap_progress() if wide is not None else None
    drawing = pfm.run(img, gen_area, project.drawing_set, params, seed=seed,
                      on_progress=on_progress, paint_loader=project.open_field_mask,
                      draft=draft)
    if wide is not None:
        try:  # logging is best-effort — never let metric extraction break generation
            wide.set(shapes=drawing.total(),
                     length_mm=round(svg_io.estimate_path_length_mm(drawing)))
        except Exception:
            pass
    svg = svg_io.to_svg(drawing)
    layer.svg = svg
    if is_raster_layer:
        # The strokes live in layer-local mm: the layer keeps its raster
        # identity, size and transform, and the svg rides along with them.
        if not data.get('display_mode') and layer.display_mode == 'raster':
            layer.display_mode = 'both'
        else:
            layer.display_mode = _normalize_display_mode(
                data.get('display_mode') or layer.display_mode)
        layer.source = {
            **layer.source,
            'pfm_id': pfm_id,
            'params': params,
            'drawing_set': project.drawing_set.to_dict(),
        }
    else:
        layer.width, layer.height = parse_svg_size_mm(svg)
        layer.kind = 'pathfinding'
        layer.region_id = region.id if region else None
        layer.display_mode = _normalize_display_mode(data.get('display_mode') or layer.display_mode)
        layer.source = {
            'pfm_id': pfm_id,
            'params': params,
            'area': project.area.to_dict(),
            'drawing_set': project.drawing_set.to_dict(),
            'region_id': region.id if region else None,
            'region_name': region.name if region else None,
        }
    # With a region, occlude only its bounding box; otherwise the layer occludes
    # everything beneath its full footprint.
    layer.occlusion_mask = (
        _region_occlusion_mask(region, layer, project=project) if region
        else {'type': 'rect', 'x': 0.0, 'y': 0.0,
              'width': round(layer.width, 4), 'height': round(layer.height, 4)}
    )
    layer.pathfinding_style = {
        'enabled': bool(data.get('enabled', style.get('enabled', True))),
        'pfm_id': pfm_id,
        'params': params,
        # A draft render is a low-res sketch: keep the style 'stale' so the
        # badge honestly says Apply is still needed for final quality.
        'status': 'stale' if draft else 'clean',
        'error': '',
        'cache': {
            'generated_at': time.time(),
            'svg_path': layer.svg_path,
            'region_id': region.id if region else None,
            'draft': draft,
        },
    }
    return drawing, None

@routes.route('/api/composition/layers/<layer_id>/pathfinding/generate', methods=['POST'])
def api_composition_layer_pathfinding_generate(layer_id):
    data = request.json or {}
    w = WideEvent('worker.pathfinding', g.request_id)
    w.set(layer_id=layer_id)
    # Registering the operation makes this run visible to
    # _project_transition_blocked, which previously only saw background threads
    # and so happily switched projects out from under a multi-minute generate.
    with track_operation() as project:
        # Resolve the layer only after capturing and registering the project.
        # Looking it up first left a small but real window where the layer came
        # from the old project and track_operation captured the new one.
        layer = next(
            (item for item in project.composition.layers if item.id == layer_id),
            None,
        )
        if layer is None:
            return jsonify(error='Unknown layer'), 404
        try:
            drawing, error = _generate_pathfinding_for_layer(
                layer, data, wide=w, project=project)
        except Exception as exc:
            # Never surface a blank error — some exceptions stringify to "".
            message = str(exc) or f'{type(exc).__name__} during path finding'
            style = _normalize_pathfinding_style(layer.pathfinding_style)
            style['status'] = 'error'
            style['error'] = message
            layer.pathfinding_style = style
            _save_layers_if_current(project)
            w.emit('error', level=logging.ERROR, error=message)
            return jsonify(
                error=message,
                composition=_composition_payload(project),
            ), 500
        if error:
            message, status = error
            style = _normalize_pathfinding_style(layer.pathfinding_style)
            style['status'] = 'error'
            style['error'] = message
            layer.pathfinding_style = style
            # Keep the last good SVG in place: a missing custom PFM prevents
            # regeneration, but it must not destroy artwork already cached in the
            # project. Persist only the error state so the UI can explain why Apply
            # failed while continuing to preview/export the existing layer.
            _save_layers_if_current(project)
            w.emit('error', level=logging.WARNING, error=message)
            return jsonify(
                error=message,
                composition=_composition_payload(project),
            ), status
        if operation_project_changed(project):
            # The guard should have refused the switch, but if one slipped
            # through, discard rather than write this layer into another
            # project's directory.
            w.emit('error', level=logging.WARNING, error='project changed mid-generate')
            return jsonify(error='Project changed while generating; result discarded',
                           composition=_composition_payload(project)), 409
        SESSION.drawing = drawing
        project.save_composition_layers()
        _sync_current_svg_from_composition()

        # Per-run stats (shape totals + per-pen counts) used to drive the Pens
        # panel usage % and the status bar. Keep response construction inside
        # the operation too, so it cannot accidentally return the next
        # project's composition after releasing the transition guard.
        stats = None
        try:
            per_pen = [
                {'name': item.pen.name, 'colour': item.pen.colour,
                 'count': item.count()}
                for item in drawing.layers
                if item.count()
            ]
            try:
                length_mm = round(svg_io.estimate_path_length_mm(drawing))
            except Exception:
                length_mm = 0
            stats = {
                'total': drawing.total(),
                'length_mm': length_mm,
                'backend': accel.backend_name(),
                'per_pen': per_pen,
            }
        except Exception:
            pass
        w.emit('success')
        payload = {'ok': True, 'composition': _composition_payload(project)}
        if stats is not None:
            payload['stats'] = stats
        return jsonify(**payload)

@routes.route('/api/settings', methods=['GET', 'POST'])
def settings_route():
    global cfg
    if request.method == 'POST':
        data = request.json or {}
        for k, v in data.items():
            if k in DEFAULTS:
                ref = DEFAULTS[k]
                if isinstance(ref, bool):
                    cfg[k] = bool(v)
                elif isinstance(ref, int):
                    cfg[k] = int(float(v))
                elif isinstance(ref, float):
                    cfg[k] = float(v)
                else:
                    cfg[k] = v
        save_cfg(cfg)
        return jsonify(ok=True, cfg=cfg)
    # port_presets drives the Setup tab's shortcut buttons. Served from here so
    # the addresses live in one configurable place instead of being duplicated
    # as string literals in the Svelte panel.
    return jsonify({**cfg, 'port_presets': PORT_PRESETS})

@routes.route('/api/manual', methods=['POST'])
def manual():
    data = request.json or {}
    cmd  = data.get('cmd')
    # Every manual command starts with '$X' (alarm unlock) and 'home' sends
    # '$H'. Landing either mid-plot would clear the plot's alarm state or drag
    # the head across the drawing, so refuse rather than queue: an operator
    # pressing Pen Up wants an answer now, not in twenty minutes.
    if not _serial_lock.acquire(blocking=False):
        return jsonify(error='Plotter busy — a plot is running.'), 409
    ser = None
    try:
        ser = open_serial(cfg['port'], timeout=5)
        time.sleep(2)
        if ser.in_waiting:
            ser.read(ser.in_waiting)

        def send(c, timeout=10):
            ser.write((c + '\n').encode())
            t0 = time.time()
            while time.time() - t0 < timeout:
                ln = ser.readline().decode('utf-8', 'replace').strip()
                if ln.lower() == 'ok':
                    return ln
            return ''

        send('$X')
        result = {}

        if cmd == 'home':
            ser.write(b'$H\n')
            t0 = time.time()
            while time.time() - t0 < 30:
                ln = ser.readline().decode('utf-8', 'replace').strip()
                if ln.lower() == 'ok':
                    break
        elif cmd == 'pen_up':
            send('G21'); send('G90')
            send(f"G00 Z{cfg['pen_pos_up']} F{cfg['pen_rate_raise']}")
        elif cmd == 'pen_down':
            send('G21'); send('G90')
            send(f"G00 Z{cfg['pen_pos_down']} F{cfg['pen_rate_lower']}")
        elif cmd == 'motors_off':
            send('$SLP')
        elif cmd == 'walk':
            dx = float(data.get('dx', 0))
            dy = float(data.get('dy', 0))
            send('G21'); send('G91')
            send(f'G00 X{dx:.2f} Y{-dy:.2f} F{cfg["speed_penup"]}')
            send('G90')
        elif cmd == 'status':
            ser.write(b'?\n')
            time.sleep(0.3)
            result['status'] = ser.read(ser.in_waiting).decode('utf-8', 'replace').strip()
        elif cmd == 'cycle_pen':
            send('G21'); send('G90')
            send(f"G00 Z{cfg['pen_pos_down']} F{cfg['pen_rate_lower']}")
            time.sleep(0.5)
            send(f"G00 Z{cfg['pen_pos_up']} F{cfg['pen_rate_raise']}")

        return jsonify(ok=True, **result)
    except Exception as exc:
        return jsonify(error=str(exc)), 500
    finally:
        # The old code closed on the success path only, leaking the FD (and now
        # the lock) whenever a command raised.
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        _serial_lock.release()


# ponytail: test-only — exposes captured fake-serial G-code so e2e can assert
# emitted commands (K7). Only registered when the fake serial is active.
if os.environ.get('PLOTTER_FAKE_SERIAL'):
    @routes.route('/api/_test/serial-log', methods=['GET', 'DELETE'])
    def _test_serial_log():
        if request.method == 'DELETE':
            _FAKE_SERIAL_WRITES.clear()
            return jsonify(ok=True)
        return jsonify(writes=list(_FAKE_SERIAL_WRITES))

# ── PlotterForge: image → PFM → drawing ──────────────────────────────────────────────

def _area_from(data, project=None):
    """Update the project's drawing area from a request dict, persist, return it."""
    project = project if project is not None else SESSION.project
    if data:
        project.area = DrawingArea.from_dict({**project.area.to_dict(), **data})
    # The composition page is derived from the area — see
    # Project.sync_page_from_area. Unconditional because it is a pure function
    # of the area and therefore idempotent, and because a project loaded before
    # the two were linked should converge on any write path, not just this one.
    project.sync_page_from_area()
    # Page size feeds compose_visible_svg's document size and page clip, so any
    # cached composed SVG is now stale.
    _sync_current_svg_from_composition()
    return project.area

def _drawing_set_from(data, project=None):
    project = project if project is not None else SESSION.project
    if data:
        project.drawing_set = DrawingSet.from_dict(data)
    return project.drawing_set

def _normalize_image_orientation(data: bytes):
    """Bake a photo's EXIF orientation into the pixels.

    PIL reports the sensor's raw dimensions while browsers auto-rotate per the
    EXIF tag, so an untransposed portrait phone photo would get a landscape
    layer box and render squeezed. Returns (bytes, width, height) with the
    orientation applied and the tag gone, so every consumer (layer box, PFM,
    browser) sees identical pixels and aspect."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    orientation = 1
    try:
        orientation = int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        pass
    if orientation == 1:
        return data, im.size[0], im.size[1]
    fmt = im.format or 'PNG'
    im = ImageOps.exif_transpose(im)
    buf = io.BytesIO()
    if fmt.upper() == 'JPEG':
        im.save(buf, 'JPEG', quality=95, exif=im.getexif())
    else:
        im.save(buf, fmt)
    return buf.getvalue(), im.size[0], im.size[1]


@routes.route('/api/image', methods=['POST'])
def api_image():
    f = request.files.get('file')
    if not f:
        return jsonify(error='No file'), 400
    data = f.read()
    try:
        data, w, h = _normalize_image_orientation(data)
    except Exception as exc:
        return jsonify(error=f'Not a readable image: {exc}'), 400
    # The source image still backs regions (SAM), field masks and the legacy
    # /api/process path; the raster layer is what the user sees and transforms.
    SESSION.project.set_image(data, f.filename)
    # Fit (never crop) the image into the drawing area and centre it there;
    # the user is free to move / resize / rotate it afterwards.
    ix, iy, iw, ih = SESSION.project.area.inner_rect_mm()
    fit = min(iw / w, ih / h)
    w_mm, h_mm = w * fit, h * fit
    name = Path(f.filename).stem or 'Image'
    layer = _composition().add_raster_layer(
        name, w_mm, h_mm,
        source={'filename': f.filename, 'natural_width': w, 'natural_height': h},
    )
    layer.x = ix + (iw - w_mm) / 2
    layer.y = iy + (ih - h_mm) / 2
    SESSION.project.set_layer_image(layer, data, f.filename)
    SESSION.project.save_composition_layers()
    _sync_current_svg_from_composition()
    image_url = f'/api/source-image?v={int(time.time() * 1000)}'
    return jsonify(ok=True, width=w, height=h, name=f.filename,
                   image_url=image_url, layer_id=layer.id,
                   composition=_composition_payload())

@routes.route('/api/source-image')
def api_source_image():
    ip = SESSION.project.image_path
    if not ip or not ip.exists():
        return jsonify(error='No image loaded'), 404
    return send_file(ip)

@routes.route('/api/segmentation/status')
def api_segmentation_status():
    return jsonify(_get_segmentation_adapter().status())

@routes.route('/api/segmentation/model', methods=['POST'])
def api_segmentation_model():
    adapter = _get_segmentation_adapter()
    try:
        adapter.set_model((request.json or {}).get('model'))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    cfg['sam_model'] = adapter.model
    save_cfg(cfg)
    return jsonify(adapter.status())

@routes.route('/api/segmentation/predict', methods=['POST'])
def api_segmentation_predict():
    data = request.json or {}
    image = SESSION.project.open_image()
    if image is None:
        return jsonify(error='No image loaded'), 400
    positive = _clean_points(data.get('positive_points'))
    negative = _clean_points(data.get('negative_points'))
    if not positive:
        return jsonify(error='At least one positive point is required'), 400
    adapter = _get_segmentation_adapter()
    w = WideEvent('worker.segmentation', g.request_id)
    w.set(model=getattr(adapter, 'model', '-'), n_pos=len(positive), n_neg=len(negative))
    try:
        mask = adapter.predict(image, positive, negative)
    except Exception as exc:
        w.emit('error', level=logging.ERROR, error=str(exc))
        return jsonify(error=str(exc), status=adapter.status()), 503
    bbox = mask_bbox(mask)
    w.emit('success', bbox=str(bbox))
    return jsonify(
        ok=True,
        mask_png=_png_data_url(mask),
        bbox_px=bbox,
        positive_points=positive,
        negative_points=negative,
    )

@routes.route('/api/regions')
def api_regions():
    return jsonify(_regions_payload())

@routes.route('/api/regions', methods=['POST'])
def api_regions_create():
    data = request.json or {}
    try:
        mask = _image_from_data_url(data.get('mask_png'))
    except Exception as exc:
        return jsonify(error=f'Invalid mask: {exc}'), 400
    if data.get('invert'):
        from PIL import ImageOps

        mask = ImageOps.invert(mask)
    region = SESSION.project.add_region(
        name=str(data.get('name') or 'Region'),
        mask=mask,
        positive_points=_clean_points(data.get('positive_points')),
        negative_points=_clean_points(data.get('negative_points')),
        bbox_px=data.get('bbox_px') or mask_bbox(mask),
    )
    return jsonify(ok=True, region=region.to_dict(), **_regions_payload())

@routes.route('/api/regions/<region_id>', methods=['PATCH'])
def api_regions_update(region_id):
    data = request.json or {}
    changes = {}
    if 'name' in data:
        changes['name'] = data.get('name')
    if 'mask_png' in data:
        try:
            changes['mask'] = _image_from_data_url(data.get('mask_png'))
        except Exception as exc:
            return jsonify(error=f'Invalid mask: {exc}'), 400
    if 'positive_points' in data:
        changes['positive_points'] = _clean_points(data.get('positive_points'))
    if 'negative_points' in data:
        changes['negative_points'] = _clean_points(data.get('negative_points'))
    if 'bbox_px' in data:
        changes['bbox_px'] = data.get('bbox_px')
    region = SESSION.project.update_region(region_id, **changes)
    if region is None:
        return jsonify(error='Unknown region'), 404
    return jsonify(ok=True, region=region.to_dict(), **_regions_payload())

@routes.route('/api/regions/<region_id>', methods=['DELETE'])
def api_regions_delete(region_id):
    if not SESSION.project.delete_region(region_id):
        return jsonify(error='Unknown region'), 404
    return jsonify(ok=True, **_regions_payload())

@routes.route('/api/regions/<region_id>/mask')
def api_regions_mask(region_id):
    region = SESSION.project.get_region(region_id)
    if region is None:
        return jsonify(error='Unknown region'), 404
    path = SESSION.project.dir / region.mask_path
    if not path.exists():
        return jsonify(error='Region mask missing'), 404
    return send_file(path, mimetype='image/png')

# ── painted field masks (grayscale rasters driving spatial parameter fields) ─

@routes.route('/api/fields')
def api_field_masks():
    return jsonify(field_masks=[{'id': m['id'], 'name': m['name']}
                                for m in SESSION.project.field_masks])

@routes.route('/api/fields', methods=['POST'])
def api_field_masks_create():
    data = request.json or {}
    try:
        image = _image_from_data_url(data.get('image'))
    except Exception as exc:
        return jsonify(error=f'Invalid image: {exc}'), 400
    mask = SESSION.project.add_field_mask(str(data.get('name') or 'Field mask'), image)
    return jsonify(ok=True, field_mask={'id': mask['id'], 'name': mask['name']})

@routes.route('/api/fields/<fid>.png')
def api_field_mask_png(fid):
    mask = SESSION.project.get_field_mask(fid)
    if mask is None:
        return jsonify(error='Unknown field mask'), 404
    path = SESSION.project.dir / mask['path']
    if not path.exists():
        return jsonify(error='Field mask file missing'), 404
    return send_file(path, mimetype='image/png')

@routes.route('/api/fields/<fid>', methods=['PATCH'])
def api_field_mask_rename(fid):
    mask = SESSION.project.get_field_mask(fid)
    if mask is None:
        return jsonify(error='Unknown field mask'), 404
    name = str((request.json or {}).get('name') or '').strip()
    if name:
        mask['name'] = name
        SESSION.project.save()
    return jsonify(ok=True, field_mask={'id': mask['id'], 'name': mask['name']})

@routes.route('/api/fields/<fid>', methods=['DELETE'])
def api_field_mask_delete(fid):
    if not SESSION.project.delete_field_mask(fid):
        return jsonify(error='Unknown field mask'), 404
    return jsonify(ok=True)

# Resolved-field preview for the binding editor: grayscale PNG of the param's
# field over the layer's working raster. Cached per (layer, param, binding).

@routes.route('/api/composition/layers/<layer_id>/field-preview')
def api_layer_field_preview(layer_id):
    layer = next((l for l in _composition().layers if l.id == layer_id), None)
    if layer is None:
        return jsonify(error='Unknown layer'), 404
    param_name = request.args.get('param') or ''
    style = layer.pathfinding_style or {}
    binding_raw = ((style.get('params') or {}).get('field_bindings') or {}).get(param_name)
    pfm_id = style.get('pfm_id') or SESSION.project.pfm_id
    if pfm_id not in REGISTRY or not binding_raw:
        return jsonify(error='No binding for this parameter'), 404
    pfm = get_pfm(pfm_id)
    param = next((p for p in pfm.params if p.name == param_name), None)
    binding = fields.normalize_binding(binding_raw, param) if param else None
    if binding is None:
        return jsonify(error='No binding for this parameter'), 404
    key = (layer_id, param_name, json.dumps(binding, sort_keys=True),
           SESSION.project.image_name)
    png = SESSION.field_preview_cache.get(key)
    if png is None:
        import numpy as np
        region_id = layer.region_id or (layer.source or {}).get('region_id')
        img = (SESSION.project.open_region_image(region_id) if SESSION.project.get_region(region_id)
               else SESSION.project.open_image())
        if img is None:
            return jsonify(error='No image available'), 404
        work = SESSION.project.area.prepare_image(img)
        seed = int((style.get('params') or {}).get('seed', 0) or 0)
        ctx = fields.FieldContext(work, seed, SESSION.project.open_field_mask)
        if binding['kind'] == 'orientation':
            raster = fields.resolve_orientation(binding, ctx)
            norm = (raster % np.pi) / np.pi
        else:
            raster = fields.resolve_scalar(binding, ctx)
            lo, hi = binding['out_min'], binding['out_max']
            norm = (raster - lo) / (hi - lo) if hi > lo else raster * 0
        from PIL import Image as _Image
        preview = _Image.fromarray(
            (np.clip(norm, 0, 1) * 255).astype(np.uint8), 'L')
        buf = io.BytesIO()
        preview.save(buf, format='PNG')
        png = buf.getvalue()
        SESSION.field_preview_cache.clear()      # tiny cache: only the latest preview
        SESSION.field_preview_cache[key] = png
    return current_app.response_class(png, mimetype='image/png')


def _import_session_dir(root, session_id):
    """Return a live import session directory, removing expired sessions."""
    if not re.fullmatch(r'[0-9a-f]{32}', session_id or ''):
        return None
    path = root / session_id
    if not path.is_dir():
        return None
    try:
        created_at = float((path / 'created_at').read_text('utf-8'))
    except (OSError, ValueError):
        shutil.rmtree(path, ignore_errors=True)
        return None
    if time.time() - created_at > _TESSELLATION_SESSION_TTL:
        shutil.rmtree(path, ignore_errors=True)
        return None
    return path


def _tessellation_session_dir(session_id):
    return _import_session_dir(_tessellation_session_root, session_id)


def _create_import_session(root, manifest):
    root.mkdir(parents=True, exist_ok=True)
    session_id = uuid.uuid4().hex
    session_dir = root / session_id
    session_dir.mkdir()
    (session_dir / 'manifest.json').write_text(
        json.dumps(manifest, separators=(',', ':')), encoding='utf-8')
    (session_dir / 'created_at').write_text(str(time.time()), encoding='utf-8')
    return session_id


def _store_session_state(session_dir, index):
    """Persist one posted SVG state into a session dir. Returns an error
    response tuple, or None on success."""
    payload = request.get_data(cache=False)
    if len(payload) > MAX_SVG_BYTES:
        return jsonify(error=f'State exceeds {MAX_SVG_BYTES} bytes'), 413
    aggregate_size = sum(
        path.stat().st_size for path in session_dir.glob('state-*.svg'))
    if aggregate_size + len(payload) > MAX_TOTAL_BYTES:
        return jsonify(error=f'Package exceeds {MAX_TOTAL_BYTES} total bytes'), 413
    state_path = session_dir / f'state-{index:02d}.svg'
    try:
        with state_path.open('xb') as handle:
            handle.write(payload)
    except FileExistsError:
        return jsonify(error=f'State {index} has already been uploaded'), 409
    return None


@routes.route('/api/tessellations/sessions', methods=['POST'])
def api_tessellation_session_create():
    manifest = request.get_json(silent=True)
    if not isinstance(manifest, dict):
        return jsonify(error='Manifest must be a JSON object'), 400
    return jsonify(session_id=_create_import_session(_tessellation_session_root,
                                                     manifest))


@routes.route('/api/tessellations/sessions/<session_id>/states/<int:index>',
           methods=['POST'])
def api_tessellation_session_state(session_id, index):
    if index < 0 or index >= 32:
        return jsonify(error='State index must be between 0 and 31'), 400
    session_dir = _tessellation_session_dir(session_id)
    if session_dir is None:
        return jsonify(error='Unknown or expired tessellation session'), 404
    error = _store_session_state(session_dir, index)
    if error is not None:
        return error
    return jsonify(ok=True, index=index)


@routes.route('/api/tessellations/sessions/<session_id>/finalize', methods=['POST'])
def api_tessellation_session_finalize(session_id):
    session_dir = _tessellation_session_dir(session_id)
    if session_dir is None:
        return jsonify(error='Unknown or expired tessellation session'), 404
    state_paths = [session_dir / f'state-{index:02d}.svg' for index in range(32)]
    missing = [index for index, path in enumerate(state_paths) if not path.is_file()]
    if missing:
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(error=f'Missing tessellation states: {missing}'), 400
    try:
        manifest = json.loads((session_dir / 'manifest.json').read_text('utf-8'))
        states = [path.read_text('utf-8') for path in state_paths]
        pattern = _tessellation_library.install(manifest, states)
    except (PatternValidationError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(error=str(exc) or 'Invalid tessellation package'), 400
    replace_tessellation_pattern(pattern)
    shutil.rmtree(session_dir, ignore_errors=True)
    return jsonify(
        ok=True,
        pattern={'id': pattern.id, 'name': pattern.name, 'source': pattern.source},
        pfms=list_pfms(),
    )


@routes.route('/api/tessellations')
def api_tessellations_list():
    return jsonify(patterns=_tessellation_library.list())


# ── Custom dither shapes (direct upload + Cavalry bake) ─────────────────────────

@routes.route('/api/shapes', methods=['POST'])
def api_shape_upload():
    f = request.files.get('file')
    if not f:
        return jsonify(error='No file'), 400
    if not f.filename.lower().endswith('.svg'):
        return jsonify(error='SVG files only'), 400
    raw = f.read()
    if len(raw) > MAX_SVG_BYTES:
        return jsonify(error=f'SVG exceeds {MAX_SVG_BYTES} bytes'), 413
    name = (request.form.get('name') or Path(f.filename).stem or 'Shape').strip()
    manifest = {'format_version': 1, 'name': name[:80],
                'state_count': 1, 'bounds': None}
    try:
        shape = _shape_library.install(manifest, [raw.decode('utf-8', 'replace')],
                                       source='upload')
    except ShapeValidationError as exc:
        return jsonify(error=str(exc) or 'Invalid shape SVG'), 400
    replace_shape_pfm(shape)
    return jsonify(
        ok=True,
        shape={'id': shape.id, 'name': shape.name, 'source': shape.source},
        pfms=list_pfms(),
    )


@routes.route('/api/shapes')
def api_shapes_list():
    return jsonify(shapes=_shape_library.list())


def _shape_session_state_count(session_dir):
    try:
        manifest = json.loads((session_dir / 'manifest.json').read_text('utf-8'))
        count = manifest.get('state_count')
        if isinstance(count, bool) or not isinstance(count, int):
            return None
        if not (1 <= count <= SHAPE_MAX_STATES):
            return None
        return count
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None


@routes.route('/api/shapes/sessions', methods=['POST'])
def api_shape_session_create():
    manifest = request.get_json(silent=True)
    if not isinstance(manifest, dict):
        return jsonify(error='Manifest must be a JSON object'), 400
    count = manifest.get('state_count')
    if isinstance(count, bool) or not isinstance(count, int) \
            or not (1 <= count <= SHAPE_MAX_STATES):
        return jsonify(
            error=f'state_count must be an integer in 1..{SHAPE_MAX_STATES}'), 400
    return jsonify(session_id=_create_import_session(_shape_session_root, manifest))


@routes.route('/api/shapes/sessions/<session_id>/states/<int:index>', methods=['POST'])
def api_shape_session_state(session_id, index):
    session_dir = _import_session_dir(_shape_session_root, session_id)
    if session_dir is None:
        return jsonify(error='Unknown or expired shape session'), 404
    count = _shape_session_state_count(session_dir)
    if count is None or index < 0 or index >= count:
        return jsonify(error=f'State index must be between 0 and {count or "?"}'), 400
    error = _store_session_state(session_dir, index)
    if error is not None:
        return error
    return jsonify(ok=True, index=index)


@routes.route('/api/shapes/sessions/<session_id>/finalize', methods=['POST'])
def api_shape_session_finalize(session_id):
    session_dir = _import_session_dir(_shape_session_root, session_id)
    if session_dir is None:
        return jsonify(error='Unknown or expired shape session'), 404
    count = _shape_session_state_count(session_dir)
    if count is None:
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(error='Invalid shape manifest'), 400
    state_paths = [session_dir / f'state-{index:02d}.svg' for index in range(count)]
    missing = [index for index, path in enumerate(state_paths) if not path.is_file()]
    if missing:
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(error=f'Missing shape states: {missing}'), 400
    try:
        manifest = json.loads((session_dir / 'manifest.json').read_text('utf-8'))
        states = [path.read_text('utf-8') for path in state_paths]
        shape = _shape_library.install(manifest, states, source='cavalry')
    except (ShapeValidationError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(error=str(exc) or 'Invalid shape package'), 400
    replace_shape_pfm(shape)
    shutil.rmtree(session_dir, ignore_errors=True)
    return jsonify(
        ok=True,
        shape={'id': shape.id, 'name': shape.name, 'source': shape.source},
        pfms=list_pfms(),
    )


@routes.route('/static/pfm-previews/<pattern_id>.png')
def custom_tessellation_preview(pattern_id):
    if re.fullmatch(r'tessellation_custom_[a-z0-9_]+', pattern_id or ''):
        preview_path = _tessellation_library.root / pattern_id / 'preview.png'
    elif re.fullmatch(r'shape_dither_custom_[a-z0-9_]+', pattern_id or ''):
        preview_path = _shape_library.root / pattern_id / 'preview.png'
    else:
        # Builtin PFM previews are plain static files; this route shadows the
        # whole /static/pfm-previews/ prefix, so serve them explicitly.
        return current_app.send_static_file(f'pfm-previews/{pattern_id}.png')
    if not preview_path.is_file():
        return jsonify(error='Unknown preview'), 404
    return send_file(preview_path, mimetype='image/png')

@routes.route('/api/pfm/list')
def api_pfm_list():
    return jsonify(pfms=list_pfms(), backend=accel.backend_name())

@routes.route('/api/pfm/<pfm_id>/schema')
def api_pfm_schema(pfm_id):
    if pfm_id not in REGISTRY:
        return jsonify(error='Unknown PFM'), 404
    p = get_pfm(pfm_id)
    return jsonify(id=p.id, name=p.name, family=p.family, style=p.style,
                   params=schema_json(p.params))

# Removed: _process_worker and POST /api/process — the legacy whole-image
# pipeline. It ran a PFM and then wrote the result into a single 'workflow'
# composition layer, duplicating ~40 lines of param validation, field-binding
# re-attachment, layer bookkeeping and cache stamping from
# _generate_pathfinding_for_layer, on a different concurrency model (thread +
# SSE vs synchronous). Per-layer generation is now the only way in.

# ── Generate step (rule-based drawing, no input image) ──────────────────────────

def _generate_worker(gid, params, seed, request_id=None):
    ev = WideEvent('worker.generate', request_id)
    ev.set(gid=gid, seed=seed, params=_params_summary(params), backend='generator')
    try:
        emit('proc', state='running', pfm=gid)
        gen = get_generator(gid)
        normalizer = gen.get('normalize')
        vals = normalizer(params) if normalizer else validate(gen['params'], params)
        emit('proc', state='progress', stage='generating', frac=0.3)
        with ev.time('generating'):
            result = gen['fn'](vals, seed=seed)          # cm
        lines, w_cm, h_cm = result[:3]
        line_pens = result[3] if len(result) > 3 else None
        emit('proc', state='progress', stage='transforming', frac=0.6)
        w_mm, h_mm = w_cm * 10.0, h_cm * 10.0
        to_mm = lambda L: [[(x * 10.0, y * 10.0) for x, y in ln] for ln in L]  # cm -> mm
        pens = SESSION.project.drawing_set.active()

        if line_pens is None:
            with ev.time('transforming'):
                lines, extras = apply_framework(lines, w_cm, h_cm, vals, seed)
            drawn = to_mm(lines + extras)
            pen = pens[0]
            svg = svg_io.lines_to_svg(drawn, w_mm, h_mm, colour=pen.colour, stroke_mm=pen.stroke_mm)
            per_pen = [{'name': pen.name, 'colour': pen.colour, 'count': len(drawn)}]
        else:
            with ev.time('transforming'):
                lines, extras, line_pens = apply_framework(
                    lines, w_cm, h_cm, vals, seed, tags=line_pens)
            lines, extras = to_mm(lines), to_mm(extras)
            # Map each line's pen bucket to a real pen (cycling); extras + untagged
            # lines draw with the first/active pen.
            n = len(pens)
            buckets = [[] for _ in pens]
            for ln, tag in zip(lines, line_pens):
                idx = 0 if tag is None else (tag % n + n) % n
                buckets[idx].append(ln)
            # Drawn framework outlines (margin/rod/crop) use the chosen border pen.
            border_idx = (int(vals.get("pen_border", 0)) % n + n) % n
            buckets[border_idx].extend(extras)
            pen_lines = list(zip(pens, buckets))
            svg = svg_io.lines_to_svg_layers(pen_lines, w_mm, h_mm)
            drawn = [ln for b in buckets for ln in b]
            per_pen = [{'name': pn.name, 'colour': pn.colour, 'count': len(b)}
                       for pn, b in pen_lines if b]
        SESSION.drawing = None                       # generators output flat polylines, not a Drawing
        _set_workflow_layer(
            svg,
            gen['name'],
            'generate',
            {'generator_id': gid, 'params': vals},
        )
        length_mm = round(svg_io.lines_length_mm(drawn))
        emit('proc', state='done',
             svg=SESSION.current_svg.decode('utf-8', 'replace') if SESSION.current_svg else svg,
             composition=_composition_payload(),
             total=len(drawn),
             length_mm=length_mm,
             backend='generator',
             per_pen=per_pen)
        ev.emit('success', shapes=len(drawn), length_mm=length_mm)
    except Exception as exc:
        emit('proc', state='error', msg=str(exc))
        ev.emit('error', level=logging.ERROR, error=str(exc))

@routes.route('/api/generate/list')
def api_generate_list():
    return jsonify(generators=list_generators())

@routes.route('/api/generate/<gid>/schema')
def api_generate_schema(gid):
    if gid not in GENERATORS:
        return jsonify(error='Unknown generator'), 404
    g = get_generator(gid)
    payload = {'id': g['id'], 'name': g['name'], 'params': schema_json(g['params'])}
    for key in ('editor', 'defaults', 'shape_types'):
        if key in g:
            payload[key] = g[key]
    return jsonify(payload)

@routes.route('/api/generate', methods=['POST'])
def api_generate():
    global _process_thread
    with SESSION.lock:
        data = request.json or {}
        gid = data.get('generator_id')
        if gid not in GENERATORS:
            return jsonify(error='Unknown generator'), 400
        if _process_thread and _process_thread.is_alive():
            return jsonify(error='Already busy'), 409
        params = data.get('params') or {}
        seed = int(data.get('seed', params.get('seed', 0)) or 0)
        _clear_last_proc_events()
        _process_thread = threading.Thread(
            target=_generate_worker, args=(gid, params, seed, g.request_id), daemon=True)
        _process_thread.start()
        return jsonify(ok=True)

@routes.route('/api/area', methods=['GET', 'POST'])
def api_area():
    if request.method == 'POST':
        _area_from(request.json or {})
        SESSION.project.save()
    return jsonify(area=SESSION.project.area.to_dict(), presets=AREA_PRESETS)

@routes.route('/api/pens', methods=['GET', 'POST'])
def api_pens():
    if request.method == 'POST':
        _drawing_set_from(request.json or {})
        SESSION.project.save()
    return jsonify(drawing_set=SESSION.project.drawing_set.to_dict(),
                   libraries=list(PEN_LIBRARIES.keys()))

@routes.route('/api/pens/library/<name>')
def api_pen_library(name):
    return jsonify(pens=[p.to_dict() for p in library_pens(name)])

@routes.route('/api/versions', methods=['GET', 'POST'])
def api_versions():
    if request.method == 'POST':
        data = request.json or {}
        # Composition-first: a version snapshots the whole visible page
        # (layers + geometry). The single-drawing path only remains for the
        # legacy pipeline when no composition exists.
        svg = _ensure_current_svg() if _composition_has_visible_layers() else None
        if svg is not None:
            polylines = svg_to_polylines(
                svg, {**cfg, 'reordering': 'none'}, respect_stop=False
            )
            if not polylines:
                return jsonify(error='Nothing to save — process a drawing first'), 400
            thumbnail = render_polyline_thumbnail(polylines)
            v = SESSION.project.add_version(
                None,
                name=data.get('name', ''),
                notes=data.get('notes', ''),
                thumbnail=thumbnail,
            )
        elif SESSION.drawing is not None:
            v = SESSION.project.add_version(SESSION.drawing, name=data.get('name', ''),
                                     notes=data.get('notes', ''))
        else:
            return jsonify(error='Nothing to save — process a drawing first'), 400
        return jsonify(ok=True, version=v.to_dict())
    return jsonify(versions=[v.to_dict() for v in SESSION.project.versions])

@routes.route('/api/versions/<vid>', methods=['DELETE', 'PATCH'])
def api_version(vid):
    v = SESSION.project.get_version(vid)
    if not v:
        return jsonify(error='Unknown version'), 404
    if request.method == 'DELETE':
        SESSION.project.delete_version(vid)
        return jsonify(ok=True)
    data = request.json or {}
    if 'rating' in data:
        v.rating = int(data['rating'])
    if 'name' in data:
        v.name = str(data['name'])
    if 'notes' in data:
        v.notes = str(data['notes'])
    SESSION.project.save()
    return jsonify(ok=True, version=v.to_dict())

@routes.route('/api/versions/<vid>/load', methods=['POST'])
def api_version_load(vid):
    version = SESSION.project.get_version(vid)
    if not version:
        return jsonify(error='Unknown version'), 404
    try:
        if not SESSION.project.load_version(vid):
            return jsonify(error='Unknown version'), 404
    except VersionSnapshotError as exc:
        return jsonify(error=str(exc)), 409
    p = get_pfm(SESSION.project.pfm_id)
    payload = dict(ok=True, pfm_id=SESSION.project.pfm_id,
                   params=SESSION.project.params, schema=schema_json(p.params),
                   area=SESSION.project.area.to_dict(),
                   drawing_set=SESSION.project.drawing_set.to_dict())
    if version.composition_snapshot:
        SESSION.drawing = None
        _recompose_current_svg()
        payload['composition'] = _composition_payload()
    return jsonify(payload)

@routes.route('/api/versions/<vid>/move', methods=['POST'])
def api_version_move(vid):
    direction = int((request.json or {}).get('direction', 0))
    SESSION.project.reorder_version(vid, direction)
    return jsonify(ok=True, versions=[v.to_dict() for v in SESSION.project.versions])

@routes.route('/api/versions/clear', methods=['POST'])
def api_versions_clear():
    SESSION.project.clear_versions()
    return jsonify(ok=True)

@routes.route('/api/version-thumb/<vid>')
def api_version_thumb(vid):
    v = SESSION.project.get_version(vid)
    if not v:
        return jsonify(error='Unknown version'), 404
    return send_file(SESSION.project.dir / v.thumbnail)

@routes.route('/api/export')
def api_export():
    if _composition_has_visible_layers():
        # Composing/clipping a complex multi-layer page can take minutes, so
        # report per-layer progress over the event stream and let the client
        # cancel it via /api/export/cancel.
        _export_stop_event.clear()

        def on_progress(done, total):
            emit('progress', phase='export', done=done, total=total)
            if _export_stop_event.is_set():
                raise RuntimeError('__stopped__')

        try:
            if request.args.get('split') == '1':
                data = layer_svg_zip(_composition(), on_progress=on_progress)
                return send_file(io.BytesIO(data),
                                 mimetype='application/zip',
                                 as_attachment=True,
                                 download_name='plot_layers.zip')
            svg = compose_visible_svg(_composition(), on_progress=on_progress)
            return send_file(io.BytesIO(svg.encode()), mimetype='image/svg+xml',
                             as_attachment=True, download_name='plot.svg')
        except RuntimeError as exc:
            if '__stopped__' in str(exc):
                return jsonify(error='Export canceled', canceled=True), 409
            raise
    if SESSION.drawing is None:
        # generator output (or uploaded SVG): export the current SVG as-is
        _ensure_current_svg()
        if SESSION.current_svg is not None:
            return send_file(io.BytesIO(SESSION.current_svg), mimetype='image/svg+xml',
                             as_attachment=True, download_name='plot.svg')
        return jsonify(error='Nothing to export'), 400
    if request.args.get('split') == '1':
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
            for i, (name, svg) in enumerate(svg_io.to_svg_layers(SESSION.drawing)):
                safe = re.sub(r'[^A-Za-z0-9_-]+', '_', name)
                z.writestr(f'{i:02d}_{safe}.svg', svg)
        buf.seek(0)
        return send_file(buf, mimetype='application/zip', as_attachment=True,
                         download_name='plot_layers.zip')
    svg = svg_io.to_svg(SESSION.drawing)
    return send_file(io.BytesIO(svg.encode()), mimetype='image/svg+xml',
                     as_attachment=True, download_name='plot.svg')


@routes.route('/api/export/cancel', methods=['POST'])
def api_export_cancel():
    # Signals an in-flight composition export to abort at its next layer boundary.
    _export_stop_event.set()
    return jsonify(ok=True)


# Backwards-compatible import surface for tests and ``python -m web.server``.
# New WSGI integrations should import ``web.app:create_app`` directly.
blueprints = (routes, project_routes)
app_components = AppComponents(
    blueprints=blueprints,
    before_request=_wide_event_start,
    after_request=_wide_event_finish,
    teardown_request=_wide_event_teardown,
)
app = create_app(components=app_components)


if __name__ == '__main__':
    host = os.environ.get('PLOTTER_HOST', '127.0.0.1')
    port = int(os.environ.get('PLOTTER_PORT', '7438'))
    print(f'Plotter server running at http://{host}:{port}')
    LOG.info('server.start', extra={'fields': {'host': host, 'port': port}})
    app.run(host=host, port=port, debug=False, threaded=True)
