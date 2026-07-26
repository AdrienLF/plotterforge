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
from dataclasses import dataclass
from typing import Any, Callable
from xml.etree import ElementTree as ET

from flask import Blueprint, g, jsonify, request, send_file

from engine import accel, svg_io
from engine.composition import (
    Composition, normalize_svg_to_page, parse_svg_size_mm,
)
from web.obslog import WideEvent


@dataclass(frozen=True)
class CompositionRouteDeps:
    session: Any

    # Composition plumbing shared with the routes still in web.server.
    composition_payload: Callable[..., dict]
    mark_composition_dirty: Callable[[], None]
    replace_selected_layer: Callable[[str, str, str, dict], Any]
    push_undo: Callable[[str], None]
    emit: Callable[..., None]

    # Layer-field normalisation. Kept in web.server because the path-finding
    # generator — extracted in its own step — shares all four.
    normalize_display_mode: Callable[[Any], str]
    normalize_pathfinding_style: Callable[..., dict]
    mark_style_stale: Callable[[Any], None]
    region_occlusion_mask: Callable[..., dict | None]

    # The synchronous path-finding operation and its project-transition guard.
    generate_pathfinding: Callable[..., tuple]
    track_operation: Callable[[], Any]
    operation_project_changed: Callable[[Any], bool]
    save_layers_if_current: Callable[[Any], bool]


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
            if region_id and session.project.get_region(region_id) is None:
                return jsonify(error='Unknown region'), 404
            layer.region_id = region_id
            region = session.project.get_region(region_id)
            layer.occlusion_mask = (
                deps.region_occlusion_mask(region, layer) if region else None)
            deps.mark_style_stale(layer)
        if 'display_mode' in data:
            try:
                layer.display_mode = deps.normalize_display_mode(data.get('display_mode'))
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
            style = deps.normalize_pathfinding_style(layer.pathfinding_style)
            style.update(dict(data.get('pathfinding_style') or {}))
            style = deps.normalize_pathfinding_style(style)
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
        layer = composition().duplicate_layer(layer_id)
        if not layer:
            return jsonify(error='Unknown layer'), 404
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
        # Create a real, selectable empty path-finding layer the size of the page.
        # The floating Path Finding window then fills it via /pathfinding/generate.
        data = request.json or {}
        comp = composition()
        name = (data.get('name') or '').strip() or f'Layer {len(comp.layers) + 1}'
        layer = comp.add_layer(_blank_page_svg(comp), name, 'pathfinding', {})
        region_id = data.get('region_id') or None
        if region_id and session.project.get_region(region_id):
            layer.region_id = region_id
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
        session.project.composition = Composition.from_dict(snap['composition'])
        commit()
        return jsonify(ok=True, undone=snap['label'],
                       composition=deps.composition_payload())

    @routes.route('/api/composition/layers/<layer_id>', methods=['DELETE'])
    def api_delete_layer(layer_id):
        layer = layer_by_id(layer_id)
        if layer is not None:
            deps.push_undo(f'delete “{layer.name}”')
        if not composition().delete_layer(layer_id):
            return jsonify(error='Unknown layer'), 404
        commit()
        return jsonify(
            ok=True,
            composition=deps.composition_payload(),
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
        project = session.project
        if layer.kind == 'raster' and layer.image_path:
            # Raster layers own their image: serve it raw (uncropped); the layer
            # transform positions it in the viewport.
            path = project.dir / layer.image_path
            if not path.exists():
                return jsonify(error='Layer image missing'), 404
            return send_file(path)
        region_id = layer.region_id or (layer.source or {}).get('region_id')
        image = (project.open_region_image(region_id) if region_id
                 else project.open_image())
        if image is None:
            return jsonify(error='No region image available'), 404
        # Match what pathfinding analysed (area.prepare_image), so the displayed
        # raster lines up with the generated paths instead of being stretched to a
        # different aspect ratio. ponytail: reuses prepare_image, no separate path.
        image = project.area.prepare_image(image)
        buf = io.BytesIO()
        image.convert('RGBA').save(buf, format='PNG')
        buf.seek(0)
        return send_file(buf, mimetype='image/png')

    def _fail_layer_style(layer, project, message):
        """Record why generation failed, keeping the layer's last good SVG.

        A missing custom PFM prevents regeneration, but it must not destroy
        artwork already cached in the project. Persist only the error state so
        the UI can explain why Apply failed while continuing to preview/export
        the existing layer.
        """
        style = deps.normalize_pathfinding_style(layer.pathfinding_style)
        style['status'] = 'error'
        style['error'] = message
        layer.pathfinding_style = style
        deps.save_layers_if_current(project)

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
        data = request.json or {}
        w = WideEvent('worker.pathfinding', g.request_id)
        w.set(layer_id=layer_id)
        # Registering the operation makes this run visible to the project
        # transition guard, which previously only saw background threads and so
        # happily switched projects out from under a multi-minute generate.
        with deps.track_operation() as project:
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
                drawing, error = deps.generate_pathfinding(
                    layer, data, wide=w, project=project)
            except Exception as exc:
                # Never surface a blank error — some exceptions stringify to "".
                message = str(exc) or f'{type(exc).__name__} during path finding'
                _fail_layer_style(layer, project, message)
                w.emit('error', level=logging.ERROR, error=message)
                return jsonify(
                    error=message,
                    composition=deps.composition_payload(project),
                ), 500
            if error:
                message, status = error
                _fail_layer_style(layer, project, message)
                w.emit('error', level=logging.WARNING, error=message)
                return jsonify(
                    error=message,
                    composition=deps.composition_payload(project),
                ), status
            if deps.operation_project_changed(project):
                # The guard should have refused the switch, but if one slipped
                # through, discard rather than write this layer into another
                # project's directory.
                w.emit('error', level=logging.WARNING,
                       error='project changed mid-generate')
                return jsonify(error='Project changed while generating; result discarded',
                               composition=deps.composition_payload(project)), 409
            session.drawing = drawing
            # Save the captured project explicitly rather than through commit():
            # the guard above just proved it is still the open one, and naming it
            # keeps the write bound to the project this run started under.
            project.save_composition_layers()
            deps.mark_composition_dirty()

            # Keep response construction inside the operation too, so it cannot
            # accidentally return the next project's composition after releasing
            # the transition guard.
            stats = _generation_stats(drawing)
            w.emit('success')
            payload = {'ok': True, 'composition': deps.composition_payload(project)}
            if stats is not None:
                payload['stats'] = stats
            return jsonify(**payload)

    return routes
