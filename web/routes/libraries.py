"""Installing custom tessellation patterns and dither shapes.

Both are user-supplied PFM content that arrives the same way: a manifest, then
one SVG per state, posted separately because a 32-state tessellation bake is far
too large for a single request. So both use the same three-step import session —
create, post states, finalize — with the same expiry, size ceilings and cleanup.
Only the state count and the validation rules differ.

An import session is a directory rather than server memory, so a half-finished
bake survives a restart and a crashed one is reclaimed by its timestamp instead
of leaking. Every failure path removes the directory: a rejected package must not
sit around holding disk.

The libraries themselves are resolved through callables rather than captured at
wiring time. Tests point them at a temporary workspace by rebinding the module
globals in ``web.server``, and capturing the objects here would silently ignore
that.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from flask import Blueprint, current_app, jsonify, request, send_file

from engine.pfm import list_pfms
from engine.pfm.shape_dither import replace_shape_pfm
from engine.pfm.tessellation import replace_tessellation_pattern
from engine.shape_library import (
    MAX_STATES as SHAPE_MAX_STATES,
    ShapeValidationError,
)
from engine.tessellation_library import (
    MAX_SVG_BYTES,
    MAX_TOTAL_BYTES,
    PatternValidationError,
)

# A tessellation is always a full 32-state bake; shapes declare their own count.
TESSELLATION_STATES = 32
SESSION_TTL_SECONDS = 60 * 60


@dataclass(frozen=True)
class LibraryRouteDeps:
    # Resolved per request — see the module docstring.
    tessellation_library: Callable[[], Any]
    tessellation_session_root: Callable[[], Path]
    shape_library: Callable[[], Any]
    shape_session_root: Callable[[], Path]
    session_ttl: float = SESSION_TTL_SECONDS


def create_library_routes(deps: LibraryRouteDeps) -> Blueprint:
    routes = Blueprint("libraries", __name__)

    def import_session_dir(root, session_id):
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
        if time.time() - created_at > deps.session_ttl:
            shutil.rmtree(path, ignore_errors=True)
            return None
        return path

    def create_import_session(root, manifest):
        root.mkdir(parents=True, exist_ok=True)
        session_id = uuid.uuid4().hex
        session_dir = root / session_id
        session_dir.mkdir()
        (session_dir / 'manifest.json').write_text(
            json.dumps(manifest, separators=(',', ':')), encoding='utf-8')
        (session_dir / 'created_at').write_text(str(time.time()), encoding='utf-8')
        return session_id

    def store_session_state(session_dir, index):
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

    def read_states(session_dir, count):
        """Paths for a complete package, or the indices that never arrived."""
        paths = [session_dir / f'state-{index:02d}.svg' for index in range(count)]
        missing = [index for index, path in enumerate(paths) if not path.is_file()]
        return paths, missing

    def tessellation_session_dir(session_id):
        return import_session_dir(deps.tessellation_session_root(), session_id)

    def shape_session_dir(session_id):
        return import_session_dir(deps.shape_session_root(), session_id)

    def shape_session_state_count(session_dir):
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

    # ── tessellation patterns ───────────────────────────────────────────────

    @routes.route('/api/tessellations/sessions', methods=['POST'])
    def api_tessellation_session_create():
        manifest = request.get_json(silent=True)
        if not isinstance(manifest, dict):
            return jsonify(error='Manifest must be a JSON object'), 400
        return jsonify(session_id=create_import_session(
            deps.tessellation_session_root(), manifest))

    @routes.route('/api/tessellations/sessions/<session_id>/states/<int:index>',
                  methods=['POST'])
    def api_tessellation_session_state(session_id, index):
        if index < 0 or index >= TESSELLATION_STATES:
            return jsonify(
                error=f'State index must be between 0 and {TESSELLATION_STATES - 1}'), 400
        session_dir = tessellation_session_dir(session_id)
        if session_dir is None:
            return jsonify(error='Unknown or expired tessellation session'), 404
        error = store_session_state(session_dir, index)
        if error is not None:
            return error
        return jsonify(ok=True, index=index)

    @routes.route('/api/tessellations/sessions/<session_id>/finalize',
                  methods=['POST'])
    def api_tessellation_session_finalize(session_id):
        session_dir = tessellation_session_dir(session_id)
        if session_dir is None:
            return jsonify(error='Unknown or expired tessellation session'), 404
        state_paths, missing = read_states(session_dir, TESSELLATION_STATES)
        if missing:
            shutil.rmtree(session_dir, ignore_errors=True)
            return jsonify(error=f'Missing tessellation states: {missing}'), 400
        try:
            manifest = json.loads((session_dir / 'manifest.json').read_text('utf-8'))
            states = [path.read_text('utf-8') for path in state_paths]
            pattern = deps.tessellation_library().install(manifest, states)
        except (PatternValidationError, UnicodeError, json.JSONDecodeError,
                ValueError) as exc:
            shutil.rmtree(session_dir, ignore_errors=True)
            return jsonify(error=str(exc) or 'Invalid tessellation package'), 400
        replace_tessellation_pattern(pattern)
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(
            ok=True,
            pattern={'id': pattern.id, 'name': pattern.name,
                     'source': pattern.source},
            pfms=list_pfms(),
        )

    @routes.route('/api/tessellations')
    def api_tessellations_list():
        return jsonify(patterns=deps.tessellation_library().list())

    # ── custom dither shapes (direct upload + Cavalry bake) ─────────────────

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
            shape = deps.shape_library().install(
                manifest, [raw.decode('utf-8', 'replace')], source='upload')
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
        return jsonify(shapes=deps.shape_library().list())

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
        return jsonify(session_id=create_import_session(
            deps.shape_session_root(), manifest))

    @routes.route('/api/shapes/sessions/<session_id>/states/<int:index>',
                  methods=['POST'])
    def api_shape_session_state(session_id, index):
        session_dir = shape_session_dir(session_id)
        if session_dir is None:
            return jsonify(error='Unknown or expired shape session'), 404
        count = shape_session_state_count(session_dir)
        if count is None or index < 0 or index >= count:
            return jsonify(
                error=f'State index must be between 0 and {count or "?"}'), 400
        error = store_session_state(session_dir, index)
        if error is not None:
            return error
        return jsonify(ok=True, index=index)

    @routes.route('/api/shapes/sessions/<session_id>/finalize', methods=['POST'])
    def api_shape_session_finalize(session_id):
        session_dir = shape_session_dir(session_id)
        if session_dir is None:
            return jsonify(error='Unknown or expired shape session'), 404
        count = shape_session_state_count(session_dir)
        if count is None:
            shutil.rmtree(session_dir, ignore_errors=True)
            return jsonify(error='Invalid shape manifest'), 400
        state_paths, missing = read_states(session_dir, count)
        if missing:
            shutil.rmtree(session_dir, ignore_errors=True)
            return jsonify(error=f'Missing shape states: {missing}'), 400
        try:
            manifest = json.loads((session_dir / 'manifest.json').read_text('utf-8'))
            states = [path.read_text('utf-8') for path in state_paths]
            shape = deps.shape_library().install(manifest, states, source='cavalry')
        except (ShapeValidationError, UnicodeError, json.JSONDecodeError,
                ValueError) as exc:
            shutil.rmtree(session_dir, ignore_errors=True)
            return jsonify(error=str(exc) or 'Invalid shape package'), 400
        replace_shape_pfm(shape)
        shutil.rmtree(session_dir, ignore_errors=True)
        return jsonify(
            ok=True,
            shape={'id': shape.id, 'name': shape.name, 'source': shape.source},
            pfms=list_pfms(),
        )

    # ── previews ────────────────────────────────────────────────────────────

    @routes.route('/static/pfm-previews/<pattern_id>.png')
    def custom_tessellation_preview(pattern_id):
        if re.fullmatch(r'tessellation_custom_[a-z0-9_]+', pattern_id or ''):
            preview_path = deps.tessellation_library().root / pattern_id / 'preview.png'
        elif re.fullmatch(r'shape_dither_custom_[a-z0-9_]+', pattern_id or ''):
            preview_path = deps.shape_library().root / pattern_id / 'preview.png'
        else:
            # Builtin PFM previews are plain static files; this route shadows the
            # whole /static/pfm-previews/ prefix, so serve them explicitly.
            return current_app.send_static_file(f'pfm-previews/{pattern_id}.png')
        if not preview_path.is_file():
            return jsonify(error='Unknown preview'), 404
        return send_file(preview_path, mimetype='image/png')

    return routes
