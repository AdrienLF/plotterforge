"""Source image, SAM2 regions, and painted field masks.

One family, despite the three names: everything here is about the raster the
drawing is derived from. The source image feeds it, regions carve it into parts
a PFM can be pointed at, and field masks paint per-pixel parameter values over
it. They share the same data-URL plumbing, the same "unknown id is a 404" shape,
and the same project accessors.

``LocalSam2Adapter`` stays in ``integrations/sam2.py`` — checkpoint downloads and
model loading are infrastructure, not routing. This module only decides when to
build one and what its errors look like over HTTP.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from flask import Blueprint, current_app, g, jsonify, request, send_file

from engine import fields
from engine.pfm import REGISTRY, get as get_pfm
from engine.regions import mask_bbox
from integrations.sam2 import LocalSam2Adapter
from web import layers
from web.contracts import Composition as CompositionContract, RegionsPayload
from web.obslog import WideEvent


@dataclass(frozen=True)
class SegmentationRouteDeps:
    session: Any
    # Server settings, for the chosen SAM2 checkpoint. The adapter itself never
    # reads server config.
    settings: dict
    save_settings: Callable[[dict], None]
    composition_payload: Callable[..., CompositionContract]
    mark_composition_dirty: Callable[[], None]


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


def create_segmentation_routes(deps: SegmentationRouteDeps) -> Blueprint:
    routes = Blueprint("segmentation", __name__)
    session = deps.session

    def regions_payload() -> RegionsPayload:
        return {
            'regions': [r.to_dict() for r in getattr(session.project, 'regions', [])],
            'selected_region_id': getattr(session.project, 'selected_region_id', None),
        }

    def segmentation_adapter():
        if session.segmentation_adapter is None:
            session.segmentation_adapter = LocalSam2Adapter(
                model=deps.settings.get('sam_model'))
        return session.segmentation_adapter

    # ── source image ────────────────────────────────────────────────────────

    @routes.route('/api/image', methods=['POST'])
    def api_image():
        f = request.files.get('file')
        if not f:
            return jsonify(error='No file'), 400
        layer_kind = str(request.form.get('layer_kind') or 'raster')
        if layer_kind not in ('raster', 'pathfinding'):
            return jsonify(error='Unknown image layer kind'), 400
        data = f.read()
        try:
            data, w, h = _normalize_image_orientation(data)
        except Exception as exc:
            return jsonify(error=f'Not a readable image: {exc}'), 400
        # Writing a full-resolution photo into the project twice (source image
        # plus raster layer) is slow enough to overlap a project switch, so it
        # registers as an operation and writes to the project it captured.
        with session.operation('an image import') as project:
            # Fit (never crop) the image into the drawing area and centre it
            # there; the user is free to move / resize / rotate it afterwards.
            ix, iy, iw, ih = project.area.inner_rect_mm()
            fit = min(iw / w, ih / h)
            w_mm, h_mm = w * fit, h * fit
            name = Path(f.filename).stem or 'Image'
            layer = project.composition.add_raster_layer(
                name, w_mm, h_mm,
                source={'filename': f.filename,
                        'natural_width': w, 'natural_height': h},
            )
            if layer_kind == 'pathfinding':
                # Importing from the path-finding chooser creates the target
                # itself. Creating a raster and then cloning it into a second
                # layer made one user action visibly add two layers.
                layer.kind = 'pathfinding'
                layer.display_mode = 'pathfinding'
                layer.source['raster_source_layer_id'] = layer.id
            layer.x = ix + (iw - w_mm) / 2
            layer.y = iy + (ih - h_mm) / 2
            project.set_layer_image(layer, data, f.filename)
            # Segmentation/paint tools point at this real layer. No second
            # project-global copy is written.
            project.activate_source_layer(layer, f.filename)
            if not session.save_layers_if_current(project):
                return jsonify(
                    error='Project changed while importing; image discarded'), 409
            deps.mark_composition_dirty()
            image_url = f'/api/source-image?v={int(time.time() * 1000)}'
            return jsonify(ok=True, width=w, height=h, name=f.filename,
                           image_url=image_url, layer_id=layer.id,
                           composition=deps.composition_payload(project))

    @routes.route('/api/source-image')
    def api_source_image():
        ip = session.project.image_path
        if not ip or not ip.exists():
            return jsonify(error='No image loaded'), 404
        return send_file(ip)

    # ── SAM2 segmentation ───────────────────────────────────────────────────

    @routes.route('/api/segmentation/status')
    def api_segmentation_status():
        return jsonify(segmentation_adapter().status())

    @routes.route('/api/segmentation/model', methods=['POST'])
    def api_segmentation_model():
        adapter = segmentation_adapter()
        try:
            adapter.set_model((request.json or {}).get('model'))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        deps.settings['sam_model'] = adapter.model
        deps.save_settings(deps.settings)
        return jsonify(adapter.status())

    @routes.route('/api/segmentation/predict', methods=['POST'])
    def api_segmentation_predict():
        data = request.json or {}
        image = session.project.open_image()
        if image is None:
            return jsonify(error='No image loaded'), 400
        positive = _clean_points(data.get('positive_points'))
        negative = _clean_points(data.get('negative_points'))
        if not positive:
            return jsonify(error='At least one positive point is required'), 400
        adapter = segmentation_adapter()
        w = WideEvent('worker.segmentation', g.request_id)
        w.set(model=getattr(adapter, 'model', '-'),
              n_pos=len(positive), n_neg=len(negative))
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

    # ── regions ─────────────────────────────────────────────────────────────

    @routes.route('/api/regions')
    def api_regions():
        return jsonify(regions_payload())

    @routes.route('/api/regions', methods=['POST'])
    def api_regions_create():
        data = request.json or {}
        try:
            mask = _image_from_data_url(data.get('mask_png'))
        except Exception as exc:
            return jsonify(error=f'Invalid mask: {exc}'), 400
        if (
            hasattr(session.project, 'source_layer')
            and session.project.source_layer() is None
        ):
            return jsonify(error='No image layer selected'), 400
        if data.get('invert'):
            from PIL import ImageOps

            mask = ImageOps.invert(mask)
        region = session.project.add_region(
            name=str(data.get('name') or 'Region'),
            mask=mask,
            positive_points=_clean_points(data.get('positive_points')),
            negative_points=_clean_points(data.get('negative_points')),
            bbox_px=data.get('bbox_px') or mask_bbox(mask),
        )
        return jsonify(ok=True, region=region.to_dict(), **regions_payload())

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
        region = session.project.update_region(region_id, **changes)
        if region is None:
            return jsonify(error='Unknown region'), 404
        return jsonify(ok=True, region=region.to_dict(), **regions_payload())

    @routes.route('/api/regions/<region_id>', methods=['DELETE'])
    def api_regions_delete(region_id):
        if not session.project.delete_region(region_id):
            return jsonify(error='Unknown region'), 404
        session.field_preview_cache.clear()
        return jsonify(ok=True, **regions_payload())

    @routes.route('/api/regions/<region_id>/mask')
    def api_regions_mask(region_id):
        region = session.project.get_region(region_id)
        if region is None:
            return jsonify(error='Unknown region'), 404
        path = session.project.dir / region.mask_path
        if not path.exists():
            return jsonify(error='Region mask missing'), 404
        return send_file(path, mimetype='image/png')

    # ── painted field masks (grayscale rasters driving spatial parameter fields) ─

    @routes.route('/api/fields')
    def api_field_masks():
        return jsonify(field_masks=[{'id': m['id'], 'name': m['name']}
                                    for m in session.project.field_masks])

    @routes.route('/api/fields', methods=['POST'])
    def api_field_masks_create():
        data = request.json or {}
        try:
            image = _image_from_data_url(data.get('image'))
        except Exception as exc:
            return jsonify(error=f'Invalid image: {exc}'), 400
        if (
            hasattr(session.project, 'source_layer')
            and session.project.source_layer() is None
        ):
            return jsonify(error='No image layer selected'), 400
        mask = session.project.add_field_mask(
            str(data.get('name') or 'Field mask'), image)
        return jsonify(ok=True, field_mask={'id': mask['id'], 'name': mask['name']})

    @routes.route('/api/fields/<fid>.png')
    def api_field_mask_png(fid):
        mask = session.project.get_field_mask(fid)
        if mask is None:
            return jsonify(error='Unknown field mask'), 404
        path = session.project.dir / mask['path']
        if not path.exists():
            return jsonify(error='Field mask file missing'), 404
        return send_file(path, mimetype='image/png')

    @routes.route('/api/fields/<fid>', methods=['PATCH'])
    def api_field_mask_rename(fid):
        mask = session.project.get_field_mask(fid)
        if mask is None:
            return jsonify(error='Unknown field mask'), 404
        name = str((request.json or {}).get('name') or '').strip()
        if name:
            mask['name'] = name
            session.project.save()
        return jsonify(ok=True, field_mask={'id': mask['id'], 'name': mask['name']})

    @routes.route('/api/fields/<fid>', methods=['DELETE'])
    def api_field_mask_delete(fid):
        if not session.project.delete_field_mask(fid):
            return jsonify(error='Unknown field mask'), 404
        session.field_preview_cache.clear()
        return jsonify(ok=True)

    # Resolved-field preview for the binding editor: grayscale PNG of the param's
    # field over the layer's working raster. Cached per (layer, param, binding).
    # The URL sits under /api/composition/ because the SPA asks for it while
    # editing a layer, but the work is all raster: it belongs here.

    @routes.route('/api/composition/layers/<layer_id>/field-preview')
    def api_layer_field_preview(layer_id):
        project = session.project
        layer = next((l for l in project.composition.layers if l.id == layer_id), None)
        if layer is None:
            return jsonify(error='Unknown layer'), 404
        param_name = request.args.get('param') or ''
        style = layer.pathfinding_style or {}
        binding_raw = (
            (style.get('params') or {}).get('field_bindings') or {}).get(param_name)
        pfm_id = style.get('pfm_id') or project.pfm_id
        if pfm_id not in REGISTRY or not binding_raw:
            return jsonify(error='No binding for this parameter'), 404
        pfm = get_pfm(pfm_id)
        param = next((p for p in pfm.params if p.name == param_name), None)
        binding = fields.normalize_binding(binding_raw, param) if param else None
        if binding is None:
            return jsonify(error='No binding for this parameter'), 404
        key = (layer_id, param_name, json.dumps(binding, sort_keys=True),
               layer.image_path)
        png = session.field_preview_cache.get(key)
        if png is None:
            import numpy as np
            region_id = layer.region_id or (layer.source or {}).get('region_id')
            img = (
                project.open_layer_region_image(layer, region_id)
                if project.get_region(region_id)
                else project.open_layer_image(layer)
            )
            if img is None:
                return jsonify(error='Layer has no raster source'), 404
            work = layers.layer_drawing_area(project, layer).prepare_image(img)
            seed = int((style.get('params') or {}).get('seed', 0) or 0)
            paint_loader = (
                lambda field_id: project.open_layer_field_mask(layer, field_id)
                if hasattr(project, 'open_layer_field_mask')
                else project.open_field_mask(field_id)
            )
            ctx = fields.FieldContext(work, seed, paint_loader)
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
            session.field_preview_cache.clear()   # tiny cache: only the latest preview
            session.field_preview_cache[key] = png
        return current_app.response_class(png, mimetype='image/png')

    return routes
