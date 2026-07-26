"""Composition, upload and Cavalry-bridge HTTP routes.

Everything the browser does to the layer stack lands here: dropping in an SVG,
receiving live Cavalry frames, editing layer transforms/crops/masks, reordering,
undo, and kicking off per-layer path finding.

The domain work these routes drive still lives in ``web.server`` — layer style
normalisation, region occlusion masks, and the path-finding run itself — and is
injected rather than imported, so this module stays a request/response layer and
``web.server`` keeps its compatibility surface. The Cavalry live-bridge helpers
below, by contrast, have no callers outside these routes, so they moved with
them.
"""

from __future__ import annotations

import io
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable
from xml.etree import ElementTree as ET

from flask import Blueprint, g, jsonify, request, send_file
from PIL import Image

from engine import accel, svg_io
from engine.composition import (
    Composition, normalize_svg_to_page, parse_svg_size_mm,
)
from engine.generate import GENERATORS, get_generator
from engine.params import validate as validate_params
from web import layers
from web.contracts import Composition as CompositionContract
from web.obslog import WideEvent
from web.services import pathfinding


@dataclass(frozen=True)
class CompositionRouteDeps:
    session: Any

    # Composition plumbing shared with the routes still in web.server.
    composition_payload: Callable[..., CompositionContract]
    mark_composition_dirty: Callable[[], None]
    replace_selected_layer: Callable[[str, str, str, dict], Any]
    push_undo: Callable[[str], None]
    emit: Callable[..., None]

    # Runs the whole path-finding operation — project capture, PFM, persistence —
    # and returns a PathfindingResult or raises a PathfindingError.
    generate_pathfinding: Callable[..., Any]


# How each failure of the path-finding service reads over HTTP. The service
# knows nothing about status codes; this table is the only place that mapping
# exists.
_GENERATE_STATUS = {
    pathfinding.UnknownLayer: 404,
    pathfinding.NoSourceImage: 400,
    pathfinding.UnknownPfm: 400,
    pathfinding.UnknownRegion: 404,
    pathfinding.SourceImageUnavailable: 404,
    pathfinding.ProjectChanged: 409,
    pathfinding.GenerationFailed: 500,
}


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


def _blank_page_svg(comp):
    """An empty layer the size of the page, for layers whose content arrives
    later (path finding fills one; a Cavalry capture layer waits for a frame)."""
    page = comp.page or {}
    w = float(page.get('width') or 297)
    h = float(page.get('height') or 420)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" '
        f'height="{h}mm" viewBox="0 0 {w} {h}"></svg>'
    )


def create_composition_routes(deps: CompositionRouteDeps) -> Blueprint:
    routes = Blueprint("composition", __name__)
    session = deps.session

    def composition():
        return session.project.composition

    def layer_by_id(layer_id):
        return next((l for l in composition().layers if l.id == layer_id), None)

    def commit():
        """Persist the layer stack and invalidate the composed page SVG.

        Every mutation route does both; splitting them is how a layer edit ends
        up saved but still previewed from a stale composition.
        """
        session.project.save_composition_layers()
        deps.mark_composition_dirty()

    def source_state():
        project = session.project
        path = getattr(project, 'image_path', None)
        width = height = 0
        if path and path.exists():
            try:
                with Image.open(path) as image:
                    width, height = image.size
            except Exception:
                width = height = 0
        return {
            'image_name': getattr(project, 'image_name', ''),
            'image_url': (
                f'/api/source-image?v={int(time.time() * 1000)}'
                if path and path.exists() else None
            ),
            'image_width': width,
            'image_height': height,
            'regions': [
                region.to_dict() for region in getattr(project, 'regions', [])
            ],
            'selected_region_id': getattr(project, 'selected_region_id', None),
            'field_masks': [
                {'id': mask['id'], 'name': mask['name']}
                for mask in getattr(project, 'field_masks', [])
            ],
        }

    @routes.route('/api/upload', methods=['POST'])
    def upload():
        f = request.files.get('file')
        if not f:
            return jsonify(error='No file'), 400
        if not f.filename.lower().endswith('.svg'):
            return jsonify(error='SVG files only'), 400
        svg = f.read().decode('utf-8', 'replace')
        deps.replace_selected_layer(
            svg,
            f.filename,
            'svg',
            {'filename': f.filename},
        )
        return jsonify(
            name=f.filename,
            composition=deps.composition_payload(),
            **source_state(),
        )

    @routes.route('/api/cavalry', methods=['POST'])
    def cavalry_bridge():
        """Live bridge: Cavalry posts the current frame's SVG on scene changes.

        Cheap by design — store + dirty-flag + SSE emit; the heavy recompose stays
        deferred to plot/estimate/export like every other layer mutation.
        """
        raw = request.get_data(as_text=True)
        if '<svg' not in raw:
            return jsonify(error='Body must be an SVG document'), 400
        comp = composition()
        try:
            svg = normalize_svg_to_page(raw, comp.page)
        except ET.ParseError as exc:
            return jsonify(error=f'Unparseable SVG: {exc}'), 400
        cavalry_session = request.headers.get('X-Cavalry-Session') or 'unknown'
        layer = _cavalry_live_layer(comp)
        if layer is not None and layer.source.get('session') in (None, cavalry_session):
            # session None = layer just armed via ＋ Cavalry: adopt the first poster.
            layer.source['session'] = cavalry_session
            _cavalry_apply(layer, svg)
            commit()
            deps.emit('cavalry', session=cavalry_session)
            return jsonify(ok=True, layer_id=layer.id)
        # New Cavalry session (or no capture layer): park the frame (latest wins)
        # and ask the user. Re-emit on every post so a freshly opened SPA still
        # gets the prompt; dismissed sessions stay silent.
        session.cavalry_pending = {'session': cavalry_session, 'svg': svg}
        if cavalry_session != session.cavalry_dismissed:
            target = layer or next(reversed(_cavalry_layers(comp)), None)
            deps.emit('cavalry_session', session=cavalry_session,
                      layer_id=target.id if target else None,
                      layer_name=target.name if target else None)
        return jsonify(pending=True), 202

    @routes.route('/api/cavalry/session', methods=['POST'])
    def cavalry_session():
        """User's answer to the reconnect prompt: continue / new layer / ignore."""
        action = (request.json or {}).get('action')
        if action not in ('new', 'continue', 'dismiss'):
            return jsonify(error='action must be new, continue, or dismiss'), 400
        if session.cavalry_pending is None:
            return jsonify(error='No pending Cavalry session'), 409
        comp = composition()
        pending_session = session.cavalry_pending['session']
        svg = session.cavalry_pending['svg']
        if action == 'dismiss':
            session.cavalry_dismissed = pending_session
            session.cavalry_pending = None
            return jsonify(ok=True)
        if action == 'new':
            layer = comp.add_layer(
                svg, name=f'Cavalry {len(_cavalry_layers(comp)) + 1}', kind='svg',
                source={'bridge': 'cavalry', 'live': True, 'session': pending_session},
            )
        else:  # continue
            layer = _cavalry_live_layer(comp) or next(reversed(_cavalry_layers(comp)), None)
            if layer is None:
                return jsonify(error='No Cavalry layer to continue on'), 409
            layer.source.update(live=True, session=pending_session)
            _cavalry_apply(layer, svg)
        _cavalry_arm(comp, layer)
        session.cavalry_pending = None
        session.cavalry_dismissed = None
        commit()
        deps.emit('cavalry', session=layer.source.get('session'))
        return jsonify(ok=True, layer_id=layer.id,
                       composition=deps.composition_payload())

    @routes.route('/api/cavalry/reconnect', methods=['POST'])
    def cavalry_reconnect():
        """Re-arm a Cavalry layer as the live capture target, even after the user
        dismissed its session. Clears the dismissal and unbinds the session so the
        next incoming frame (from whatever script is posting) binds to this layer;
        if a frame is already parked, adopt it immediately."""
        layer_id = (request.json or {}).get('layer_id')
        comp = composition()
        layer = next((l for l in _cavalry_layers(comp) if l.id == layer_id), None)
        if layer is None:
            return jsonify(error='No such Cavalry layer'), 404
        session.cavalry_dismissed = None
        layer.source.update(live=True, session=None)
        _cavalry_arm(comp, layer)
        captured = False
        if session.cavalry_pending is not None:
            # A dismissed session may still be posting — adopt its latest frame now.
            layer.source['session'] = session.cavalry_pending['session']
            _cavalry_apply(layer, session.cavalry_pending['svg'])
            session.cavalry_pending = None
            captured = True
        commit()
        deps.emit('cavalry', session=layer.source.get('session'))
        # captured=True → a frame was waiting and is now live; False → armed and
        # waiting for the next Cavalry post (nothing was buffered).
        return jsonify(ok=True, layer_id=layer.id, captured=captured,
                       composition=deps.composition_payload())

    @routes.route('/api/composition')
    def api_composition():
        deps.mark_composition_dirty()
        return jsonify(
            composition=deps.composition_payload(),
        )

    @routes.route('/api/composition/layers/<layer_id>', methods=['PATCH'])
    def api_composition_layer(layer_id):
        data = request.json or {}
        layer = layer_by_id(layer_id)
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
            region = session.project.get_region(region_id)
            if region_id and region is None:
                return jsonify(error='Unknown region'), 404
            expected_source_id = str(
                (layer.source or {}).get('raster_source_layer_id') or layer.id
            )
            if (
                region
                and getattr(region, 'source_layer_id', '')
                and region.source_layer_id != expected_source_id
            ):
                return jsonify(
                    error='Region belongs to a different raster layer'), 400
            layer.region_id = region_id
            layer.occlusion_mask = (
                layers.region_occlusion_mask(session.project, region, layer)
                if region else None)
            layers.mark_style_stale(layer, session.project.pfm_id)
        if 'display_mode' in data:
            try:
                display_mode = layers.normalize_display_mode(
                    data.get('display_mode'))
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
            if layer.kind != 'raster' and display_mode != 'pathfinding':
                return jsonify(error='Vector layer supports paths only'), 400
            layer.display_mode = display_mode
        if 'occlude_below' in data:
            layer.occlude_below = bool(data.get('occlude_below'))
        if 'occlusion_mode' in data:
            layer.occlusion_mode = 'strokes' if data.get('occlusion_mode') == 'strokes' else 'mask'
        if 'occlusion_mask' in data:
            layer.occlusion_mask = _validate_mask(data['occlusion_mask'])
        if 'pathfinding_style' in data:
            default_pfm_id = session.project.pfm_id
            before = json.dumps(layer.pathfinding_style or {}, sort_keys=True)
            style = layers.normalize_pathfinding_style(
                layer.pathfinding_style, default_pfm_id)
            style.update(dict(data.get('pathfinding_style') or {}))
            style = layers.normalize_pathfinding_style(style, default_pfm_id)
            after = json.dumps(style, sort_keys=True)
            if after != before and 'status' not in (data.get('pathfinding_style') or {}):
                style['status'] = 'stale'
            layer.pathfinding_style = style
        if data.get('selected'):
            composition().selected_layer_id = layer.id
        commit()
        return jsonify(
            ok=True,
            composition=deps.composition_payload(),
        )

    @routes.route('/api/composition/layers/<layer_id>/crop-to-content', methods=['POST'])
    def api_crop_to_content(layer_id):
        from engine.layer_clip import layer_content_bbox
        layer = layer_by_id(layer_id)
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
        layer.crop = {'x': x0, 'y': y0, 'width': max(0.0, x1 - x0),
                      'height': max(0.0, y1 - y0)}
        commit()
        return jsonify(ok=True, composition=deps.composition_payload())

    @routes.route('/api/composition/layers/<layer_id>/duplicate', methods=['POST'])
    def api_duplicate_layer(layer_id):
        source = layer_by_id(layer_id)
        layer = composition().duplicate_layer(layer_id)
        if not layer:
            return jsonify(error='Unknown layer'), 404
        if (
            source and source.image_path
            and hasattr(session.project, 'clone_layer_image')
        ):
            session.project.clone_layer_image(source, layer)
        commit()
        return jsonify(
            ok=True,
            composition=deps.composition_payload(),
        )

    @routes.route('/api/composition/new-layer', methods=['POST'])
    def api_new_layer():
        # Clear the selection so the next generate / pathfinding / upload creates a
        # fresh layer instead of replacing the current one.
        composition().selected_layer_id = None
        commit()
        return jsonify(ok=True, composition=deps.composition_payload())

    @routes.route('/api/composition/add-layer', methods=['POST'])
    def api_add_layer():
        # A path-finding layer always owns a cloned raster. The caller must name
        # that source explicitly (or choose a region, which names its source);
        # never guess from the project's last-active image when several raster
        # layers may exist.
        data = request.json or {}
        comp = composition()
        region_id = data.get('region_id') or None
        region = session.project.get_region(region_id) if region_id else None
        if region_id and region is None:
            return jsonify(error='Unknown region'), 404
        requested_source_id = str(data.get('source_layer_id') or '')
        source_layer_id = (
            requested_source_id
            or (getattr(region, 'source_layer_id', None) if region else None)
        )
        if not source_layer_id:
            return jsonify(
                error='Path-finding layer requires a raster source'), 400
        source_layer = layer_by_id(source_layer_id) if source_layer_id else None
        if source_layer is None or not source_layer.image_path:
            return jsonify(error='Unknown raster source layer'), 404
        if (
            region
            and getattr(region, 'source_layer_id', '')
            and source_layer_id != region.source_layer_id
        ):
            return jsonify(
                error='Region belongs to a different raster layer'), 400
        name = (data.get('name') or '').strip() or f'Layer {len(comp.layers) + 1}'
        previous_selected_id = comp.selected_layer_id
        layer = comp.add_layer(_blank_page_svg(comp), name, 'pathfinding', {})
        if not session.project.clone_layer_image(source_layer, layer):
            comp.delete_layer(layer.id)
            comp.selected_layer_id = previous_selected_id
            return jsonify(error='Raster source is unavailable'), 404
        layer.x = source_layer.x
        layer.y = source_layer.y
        layer.width = source_layer.width
        layer.height = source_layer.height
        layer.scale = source_layer.scale
        layer.rotation = source_layer.rotation
        layer.crop = dict(source_layer.crop) if source_layer.crop else None
        layer.source['raster_source_layer_id'] = source_layer.id
        if region:
            layer.region_id = region_id
        commit()
        return jsonify(ok=True, composition=deps.composition_payload())

    @routes.route('/api/composition/generator-layer', methods=['POST'])
    def api_add_generator_layer():
        """Create the generator workflow's concrete, still-empty target layer."""
        data = request.json or {}
        generator_id = str(data.get('generator_id') or '')
        if generator_id not in GENERATORS:
            return jsonify(error='Unknown generator'), 400
        raw_params = data.get('params')
        if not isinstance(raw_params, dict):
            raw_params = {}
        generator = get_generator(generator_id)
        normalizer = generator.get('normalize')
        params = (
            normalizer(raw_params)
            if normalizer else validate_params(generator['params'], raw_params)
        )
        name = (
            str(data.get('name') or '').strip()
            or str(generator['name'])
        )
        comp = composition()
        comp.add_layer(
            _blank_page_svg(comp),
            name,
            'generate',
            {
                'generator_id': generator_id,
                'params': params,
                'generated': False,
            },
        )
        commit()
        return jsonify(ok=True, composition=deps.composition_payload())

    @routes.route('/api/composition/cavalry-layer', methods=['POST'])
    def api_add_cavalry_layer():
        # Armed capture layer: adopts the first Cavalry session that posts. If a
        # frame is already parked (user clicked ＋ instead of answering the
        # reconnect prompt), bind and show it immediately.
        comp = composition()
        layer = comp.add_layer(
            _blank_page_svg(comp), f'Cavalry {len(_cavalry_layers(comp)) + 1}', 'svg',
            {'bridge': 'cavalry', 'live': True, 'session': None},
        )
        _cavalry_arm(comp, layer)
        if session.cavalry_pending is not None:
            layer.source['session'] = session.cavalry_pending['session']
            _cavalry_apply(layer, session.cavalry_pending['svg'])
            session.cavalry_pending = None
        commit()
        return jsonify(ok=True, composition=deps.composition_payload())

    @routes.route('/api/composition/undo', methods=['POST'])
    def api_composition_undo():
        stack = session.undo_stacks.get(session.project.id) or []
        if not stack:
            return jsonify(error='Nothing to undo'), 400
        snap = stack.pop()
        if hasattr(session.project, 'restore_owned_state'):
            session.project.restore_owned_state(snap)
        else:
            session.project.composition = Composition.from_dict(snap['composition'])
        commit()
        return jsonify(ok=True, undone=snap['label'],
                       composition=deps.composition_payload(), **source_state())

    @routes.route('/api/composition/layers/<layer_id>', methods=['DELETE'])
    def api_delete_layer(layer_id):
        layer = layer_by_id(layer_id)
        if layer is not None:
            deps.push_undo(f'delete “{layer.name}”')
        delete = getattr(
            session.project,
            'delete_composition_layer',
            composition().delete_layer,
        )
        if not delete(layer_id):
            return jsonify(error='Unknown layer'), 404
        cache = getattr(session, 'field_preview_cache', None)
        if cache is not None:
            cache.clear()
        commit()
        return jsonify(
            ok=True,
            composition=deps.composition_payload(),
            **source_state(),
        )

    @routes.route('/api/composition/layers/<layer_id>/move', methods=['POST'])
    def api_move_layer(layer_id):
        direction = int((request.json or {}).get('direction', 0))
        if not composition().move_layer(layer_id, direction):
            return jsonify(error='Cannot move layer'), 400
        commit()
        return jsonify(
            ok=True,
            composition=deps.composition_payload(),
        )

    @routes.route('/api/composition/layers/<layer_id>/raster')
    def api_composition_layer_raster(layer_id):
        layer = layer_by_id(layer_id)
        if not layer:
            return jsonify(error='Unknown layer'), 404
        if layer.kind not in ('raster', 'pathfinding'):
            return jsonify(error='Layer has no raster source'), 404
        if not layer.image_path:
            return jsonify(error='Layer has no raster source'), 404
        path = session.project.dir / layer.image_path
        if not path.exists():
            return jsonify(error='Layer image missing'), 404
        return send_file(path)

    @routes.route('/api/composition/layers/<layer_id>/thumbnail')
    def api_composition_layer_thumbnail(layer_id):
        """Serve a bounded preview of the raster owned by one layer."""
        layer = layer_by_id(layer_id)
        if not layer:
            return jsonify(error='Unknown layer'), 404
        if layer.kind not in ('raster', 'pathfinding'):
            return jsonify(error='Layer has no raster source'), 404
        if not layer.image_path:
            return jsonify(error='Layer has no raster source'), 404
        path = session.project.dir / layer.image_path
        if not path.exists():
            return jsonify(error='Layer image missing'), 404
        with Image.open(path) as source:
            image = source.convert('RGBA')
        image.thumbnail((96, 96), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        image.save(buf, format='PNG')
        buf.seek(0)
        response = send_file(buf, mimetype='image/png', max_age=3600)
        response.headers['Cache-Control'] = 'private, max-age=3600'
        return response

    def _generation_stats(drawing):
        """Per-run shape totals and per-pen counts driving the Pens panel usage %
        and the status bar. Best-effort: stats must never fail a good render."""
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
            return {
                'total': drawing.total(),
                'length_mm': length_mm,
                'backend': accel.backend_name(),
                'per_pen': per_pen,
            }
        except Exception:
            return None

    @routes.route('/api/composition/layers/<layer_id>/pathfinding/generate',
                  methods=['POST'])
    def api_composition_layer_pathfinding_generate(layer_id):
        """HTTP wrapper around the path-finding service.

        The service owns the run and everything it persists; this decides what
        each outcome looks like over the wire. Both branches build the response
        from the project the service reports back, never from the session — that
        is what keeps a request answered in terms of the project it was made
        about, even if the user switched in the meantime.
        """
        data = request.json or {}
        w = WideEvent('worker.pathfinding', g.request_id)
        w.set(layer_id=layer_id)
        try:
            result = deps.generate_pathfinding(layer_id, data, wide=w)
        except pathfinding.PathfindingError as exc:
            status = _GENERATE_STATUS.get(type(exc), 500)
            w.emit('error',
                   level=logging.ERROR if status >= 500 else logging.WARNING,
                   error=str(exc))
            body = {'error': str(exc)}
            if exc.project is not None:
                body['composition'] = deps.composition_payload(exc.project)
            return jsonify(**body), status
        w.emit('success')
        payload = {'ok': True,
                   'composition': deps.composition_payload(result.project)}
        stats = _generation_stats(result.drawing)
        if stats is not None:
            payload['stats'] = stats
        return jsonify(**payload)

    return routes
