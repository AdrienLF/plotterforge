"""Project settings and the things a project produces.

Drawing area and pen set are what a run is configured with; versions and export
are what comes out of it. They sit together because they are all reads and
writes of the open project rather than operations on it — none of them runs a
PFM, moves the machine, or touches the layer stack directly.

Export is the exception that proves it: composing and clipping a large page can
take minutes, so it reports progress over the event stream and can be cancelled
at a layer boundary. The stop flag lives in web.server with the other process
infrastructure and is passed in.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any, Callable

from flask import Blueprint, jsonify, request, send_file

from engine.canvas import AREA_PRESETS
from engine.composition import compose_visible_svg, layer_svg_zip
from engine.params import schema_json
from engine.pens import PEN_LIBRARIES, library_pens
from engine.pfm import get as get_pfm
from engine.project import VersionSnapshotError
from engine.versioning import render_polyline_thumbnail
from web.contracts import Composition as CompositionContract


@dataclass(frozen=True)
class ArtifactRouteDeps:
    session: Any
    settings: dict

    # Project settings writes, shared with the path-finding service because a
    # generate request may carry the same overrides.
    apply_area: Callable[..., Any]
    apply_drawing_set: Callable[..., Any]

    # Composition access. A version thumbnail and an export both need the
    # composed page, but at different freshness: a version wants it recomposed
    # now, export streams it layer by layer.
    # Both take an optional project, so a registered operation can ask about
    # the one it captured rather than whichever is open by the time it asks.
    has_visible_layers: Callable[..., bool]
    ensure_current_svg: Callable[[], bytes | None]
    recompose_current_svg: Callable[[], bytes | None]
    composition: Callable[..., Any]
    composition_payload: Callable[..., CompositionContract]

    svg_to_polylines: Callable[..., list]
    emit: Callable[..., None]
    export_stop_event: Any


def create_artifact_routes(deps: ArtifactRouteDeps) -> Blueprint:
    routes = Blueprint("artifacts", __name__)
    session = deps.session

    # ── drawing area and pens ───────────────────────────────────────────────

    @routes.route('/api/area', methods=['GET', 'POST'])
    def api_area():
        if request.method == 'POST':
            deps.apply_area(request.json or {})
            session.project.save()
        return jsonify(area=session.project.area.to_dict(), presets=AREA_PRESETS)

    @routes.route('/api/pens', methods=['GET', 'POST'])
    def api_pens():
        if request.method == 'POST':
            deps.apply_drawing_set(request.json or {})
            session.project.save()
        return jsonify(drawing_set=session.project.drawing_set.to_dict(),
                       libraries=list(PEN_LIBRARIES.keys()))

    @routes.route('/api/pens/library/<name>')
    def api_pen_library(name):
        return jsonify(pens=[p.to_dict() for p in library_pens(name)])

    # ── versions ────────────────────────────────────────────────────────────

    @routes.route('/api/versions', methods=['GET', 'POST'])
    def api_versions():
        if request.method == 'POST':
            data = request.json or {}
            # Flattening the page to build the thumbnail is the same work a plot
            # does, so this registers as an operation rather than running
            # invisibly to the transition guard.
            with session.operation('saving a version') as project:
                # A version snapshots the visible page — layers plus geometry.
                # There is no longer a second shape for the old single-Drawing
                # pipeline: what you can see is what gets saved, so hiding every
                # layer means there is nothing to snapshot rather than a version
                # of invisible content.
                svg = (deps.ensure_current_svg()
                       if deps.has_visible_layers(project) else None)
                if svg is None:
                    return jsonify(
                        error='Nothing to save — process a drawing first'), 400
                polylines = deps.svg_to_polylines(
                    svg, {**deps.settings, 'reordering': 'none'}, respect_stop=False
                )
                if not polylines:
                    return jsonify(
                        error='Nothing to save — process a drawing first'), 400
                if session.project_changed(project):
                    return jsonify(
                        error='Project changed while saving; version discarded'), 409
                version = project.add_version(
                    render_polyline_thumbnail(polylines),
                    name=data.get('name', ''),
                    notes=data.get('notes', ''),
                )
                return jsonify(ok=True, version=version.to_dict())
        return jsonify(versions=[v.to_dict() for v in session.project.versions])

    @routes.route('/api/versions/<vid>', methods=['DELETE', 'PATCH'])
    def api_version(vid):
        version = session.project.get_version(vid)
        if not version:
            return jsonify(error='Unknown version'), 404
        if request.method == 'DELETE':
            session.project.delete_version(vid)
            return jsonify(ok=True)
        data = request.json or {}
        if 'rating' in data:
            version.rating = int(data['rating'])
        if 'name' in data:
            version.name = str(data['name'])
        if 'notes' in data:
            version.notes = str(data['notes'])
        session.project.save()
        return jsonify(ok=True, version=version.to_dict())

    @routes.route('/api/versions/<vid>/load', methods=['POST'])
    def api_version_load(vid):
        version = session.project.get_version(vid)
        if not version:
            return jsonify(error='Unknown version'), 404
        try:
            if not session.project.load_version(vid):
                return jsonify(error='Unknown version'), 404
        except VersionSnapshotError as exc:
            return jsonify(error=str(exc)), 409
        pfm = get_pfm(session.project.pfm_id)
        payload = dict(ok=True, pfm_id=session.project.pfm_id,
                       params=session.project.params,
                       schema=schema_json(pfm.params),
                       area=session.project.area.to_dict(),
                       drawing_set=session.project.drawing_set.to_dict())
        if version.composition_snapshot:
            # Versions predating composition snapshots restore settings only,
            # leaving the current layer stack alone — so recompose only when the
            # layers actually changed.
            deps.recompose_current_svg()
            payload['composition'] = deps.composition_payload()
        return jsonify(payload)

    @routes.route('/api/versions/<vid>/move', methods=['POST'])
    def api_version_move(vid):
        direction = int((request.json or {}).get('direction', 0))
        session.project.reorder_version(vid, direction)
        return jsonify(ok=True,
                       versions=[v.to_dict() for v in session.project.versions])

    @routes.route('/api/versions/clear', methods=['POST'])
    def api_versions_clear():
        session.project.clear_versions()
        return jsonify(ok=True)

    @routes.route('/api/version-thumb/<vid>')
    def api_version_thumb(vid):
        version = session.project.get_version(vid)
        if not version:
            return jsonify(error='Unknown version'), 404
        return send_file(session.project.dir / version.thumbnail)

    # ── export ──────────────────────────────────────────────────────────────

    @routes.route('/api/export')
    def api_export():
        """Export the visible page, whole or split into one SVG per layer.

        Composition is the only drawing model, so there is one path here. Export
        used to fall back to the last generated Drawing when nothing was
        visible, which meant hiding every layer and exporting handed back the
        hidden work — and split-export produced per-pen files from that Drawing
        rather than the per-layer files the composition path produces, so the
        same button returned two different kinds of zip depending on invisible
        state.
        """
        # Composing/clipping a complex multi-layer page can take minutes, so
        # report per-layer progress over the event stream and let the client
        # cancel it via /api/export/cancel. Minutes of work also means the
        # project must not change underneath it: registering as an operation is
        # what makes a switch mid-export a 409 instead of a file downloaded
        # from a project the user has already left.
        with session.operation('an export') as project:
            if not deps.has_visible_layers(project):
                return jsonify(error='Nothing to export'), 400
            deps.export_stop_event.clear()

            def on_progress(done, total):
                deps.emit('progress', phase='export', done=done, total=total)
                if deps.export_stop_event.is_set():
                    raise RuntimeError('__stopped__')

            try:
                if request.args.get('split') == '1':
                    data = layer_svg_zip(deps.composition(project),
                                         on_progress=on_progress)
                    return send_file(io.BytesIO(data),
                                     mimetype='application/zip',
                                     as_attachment=True,
                                     download_name='plot_layers.zip')
                svg = compose_visible_svg(deps.composition(project),
                                          on_progress=on_progress)
                return send_file(io.BytesIO(svg.encode()), mimetype='image/svg+xml',
                                 as_attachment=True, download_name='plot.svg')
            except RuntimeError as exc:
                if '__stopped__' in str(exc):
                    return jsonify(error='Export canceled', canceled=True), 409
                raise

    @routes.route('/api/export/cancel', methods=['POST'])
    def api_export_cancel():
        # Signals an in-flight composition export to abort at its next layer
        # boundary.
        deps.export_stop_event.set()
        return jsonify(ok=True)

    return routes
