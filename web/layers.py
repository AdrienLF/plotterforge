"""Layer-level rules shared by the composition routes and the path-finding run.

None of this is HTTP and none of it is a PFM: it is the handful of decisions
about a single composition layer that both the edit routes and a generate need
to agree on — what a display mode may be, what a well-formed path-finding style
looks like, how a region becomes an occlusion mask, and what drawing area a
raster layer generates in.

Every function takes the project it works on. The originals defaulted to the
``SESSION.project`` global, which is safe for a request handler and wrong for a
generate that runs for minutes: re-reading the global mid-run is how a result
ended up normalised against one project and saved into another.
"""

from __future__ import annotations

from engine.canvas import DrawingArea
from engine.regions import mask_bbox

DISPLAY_MODES = {'raster', 'pathfinding', 'both'}
PATHFINDING_STATUSES = {'clean', 'stale', 'generating', 'error'}


def normalize_display_mode(value):
    mode = str(value or 'pathfinding')
    if mode not in DISPLAY_MODES:
        raise ValueError(f'Unknown display mode: {mode!r}')
    return mode


def normalize_pathfinding_style(value, default_pfm_id):
    """Fill in a complete, valid style dict from whatever the layer/request had."""
    data = dict(value or {})
    status = data.get('status') or 'stale'
    if status not in PATHFINDING_STATUSES:
        status = 'stale'
    return {
        'enabled': bool(data.get('enabled', True)),
        'pfm_id': str(data.get('pfm_id') or default_pfm_id),
        'params': dict(data.get('params') or {}),
        'status': status,
        'error': str(data.get('error') or ''),
        'cache': dict(data.get('cache') or {}),
    }


def mark_style_stale(layer, default_pfm_id):
    """A layer whose inputs changed still shows its old strokes; say so."""
    style = normalize_pathfinding_style(layer.pathfinding_style, default_pfm_id)
    if style.get('status') == 'clean':
        style['status'] = 'stale'
    layer.pathfinding_style = style


def mask_outline_path(mask, layer_w, layer_h):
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


def region_occlusion_mask(project, region, layer):
    image = project.open_layer_image(layer)
    if image is None:
        return None
    image_w, image_h = image.size
    if not image_w or not image_h or not layer.width or not layer.height:
        return None
    mask = project.open_region_mask(region.id)
    if mask is not None:
        outline = mask_outline_path(mask, layer.width, layer.height)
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


def layer_drawing_area(project, layer):
    """A synthetic DrawingArea matching a raster layer's own content size, so a
    PFM generates in layer-local mm: strokes then move/scale/rotate with the
    image via the layer transform, and the source is never cropped. Dividing
    the pen width by the layer scale keeps stroke density correct on the page
    after the transform is applied."""
    base = project.area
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
