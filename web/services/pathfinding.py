"""Running a path-finding model over one composition layer.

This is the app's longest synchronous operation — minutes, on the request
thread — and it is the one that most needs to know *which* project it belongs
to. It used to live in the Flask module and interleave PFM execution with
response construction, which made two things hard to see: that the run must
never re-read the current-project global once it has started, and that its
result must not be written back if the user has since switched projects.

So the whole operation lives here: validate the request's parameters, pick the
source image or region, run the PFM, stamp the resulting SVG and metadata onto
the layer, and persist — but only while the captured project is still the open
one. Failures record why on the layer (so the badge survives a reload) and then
raise; the caller decides what that means over HTTP.

No flask import, by design: the tests below the route can drive a real
generation with a fake session.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from engine import accel, fields, svg_io
from engine.params import validate
from engine.pfm import REGISTRY, get as get_pfm
from web import layers
from web.obslog import params_summary


class PathfindingError(Exception):
    """A generation that could not run, or could not be kept.

    ``project`` is the project the run was bound to. Callers report against it
    rather than the current one: after a switch, the user's request was about
    the old project and answering with the new one's layer stack is a lie.
    """

    def __init__(self, message, project=None):
        super().__init__(message)
        self.project = project


class UnknownLayer(PathfindingError):
    """The layer id is not in the captured project (stale client state)."""


class NoSourceImage(PathfindingError):
    """The project has no source image, so there is nothing to trace."""


class UnknownPfm(PathfindingError):
    """The requested path-finding model is not registered (custom PFM removed)."""


class UnknownRegion(PathfindingError):
    """The requested region is not in the captured project."""


class SourceImageUnavailable(PathfindingError):
    """The image or region exists but could not be opened."""


class ProjectChanged(PathfindingError):
    """The open project moved while the run was in flight; result discarded."""


class GenerationFailed(PathfindingError):
    """The PFM itself raised. The layer keeps its previous artwork."""


@dataclass(frozen=True)
class PathfindingDeps:
    """Collaborators the run borrows from the application module."""

    # Snapshots the composition before a regenerate overwrites artwork.
    push_undo: Callable[[str], None]
    # Apply the request's drawing-area / pen-set overrides to the project.
    apply_area: Callable[..., Any]
    apply_drawing_set: Callable[..., Any]
    # Optional ``(stage, fraction)`` sink for live progress. The run is
    # synchronous, so this is the only thing the browser hears from a generate
    # until it finishes.
    report_progress: Callable[[str, float], None] | None = None


@dataclass(frozen=True)
class PathfindingResult:
    drawing: Any
    layer: Any
    #: The project the run was bound to — serialise responses from this, not
    #: from the session, so the answer describes the request that was made.
    project: Any


def generate_layer_pathfinding(session, layer_id, data, deps, *, wide=None):
    """Generate, stamp and persist one layer. Raises `PathfindingError` on failure."""
    # Registering with the session is what makes a project switch during the
    # run a 409 instead of a race; it also yields the project to bind to.
    with session.operation('path finding') as project:
        # Resolve the layer only after capturing and registering the project.
        # Looking it up first left a small but real window where the layer came
        # from the old project and the operation captured the new one.
        layer = next(
            (item for item in project.composition.layers if item.id == layer_id),
            None,
        )
        if layer is None:
            raise UnknownLayer('Unknown layer')
        try:
            drawing = _run(session, project, layer, data, deps, wide)
        except PathfindingError as exc:
            exc.project = project
            _record_failure(session, project, layer, str(exc))
            raise
        except Exception as exc:
            # Never surface a blank error — some exceptions stringify to "".
            message = str(exc) or f'{type(exc).__name__} during path finding'
            _record_failure(session, project, layer, message)
            raise GenerationFailed(message, project) from exc
        if session.project_changed(project):
            # The transition guard should have refused the switch, but if one
            # slipped through, discard rather than write this layer into
            # another project's directory.
            raise ProjectChanged(
                'Project changed while generating; result discarded', project)
        # The Drawing itself is not kept in session state: it has already been
        # serialised onto the layer, and the caller gets it here for run stats.
        project.save_composition_layers()
        session.composition_dirty = True
        return PathfindingResult(drawing=drawing, layer=layer, project=project)


def _record_failure(session, project, layer, message):
    """Persist why Apply failed, keeping the layer's last good SVG.

    A missing custom PFM prevents regeneration, but it must not destroy artwork
    already cached in the project. Writing is conditional on the project still
    being open: otherwise a failure would save this layer into whichever project
    the user switched to.
    """
    style = layers.normalize_pathfinding_style(
        layer.pathfinding_style, project.pfm_id)
    style['status'] = 'error'
    style['error'] = message
    layer.pathfinding_style = style
    session.save_layers_if_current(project)


def _run(session, project, layer, data, deps, wide):
    image_backed = (
        layer.kind in ('raster', 'pathfinding')
        and bool(layer.image_path)
    )
    if not image_backed:
        raise NoSourceImage('Layer has no raster source')
    style = layers.normalize_pathfinding_style(
        layer.pathfinding_style, project.pfm_id)
    pfm_id = data.get('pfm_id') or style.get('pfm_id') or project.pfm_id
    if pfm_id not in REGISTRY:
        raise UnknownPfm('Unknown PFM')
    # When the request carries a region_id key (the UI always does), honour it
    # verbatim — including an explicit null meaning "whole image". Only fall back
    # to the layer's stored region when the key is absent, so switching a layer
    # back to the whole image actually takes effect instead of re-using the old
    # region from layer.source.
    if 'region_id' in data:
        region_id = data.get('region_id') or None
    else:
        region_id = layer.region_id or (layer.source or {}).get('region_id')
    region = project.get_region(region_id) if region_id else None
    if region_id and region is None:
        raise UnknownRegion(f'Unknown region {region_id!r}')
    if region is not None:
        source_layer_id = str(
            (layer.source or {}).get('raster_source_layer_id') or layer.id)
        if region.source_layer_id and region.source_layer_id != source_layer_id:
            raise UnknownRegion('Region belongs to a different raster layer')
    deps.apply_area(data.get('area'), project=project)
    deps.apply_drawing_set(data.get('drawing_set'), project=project)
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
                 params=params_summary(params), backend=accel.backend_name())
    # Every PFM reads the raster owned by its target layer. There is no project
    # fallback: deleting a layer therefore removes the only possible input.
    img = (
        project.open_layer_region_image(layer, region_id)
        if region else project.open_layer_image(layer)
    )
    gen_area = layers.layer_drawing_area(project, layer)
    if img is None:
        raise SourceImageUnavailable('No image available')
    draft = bool(data.get('draft'))
    if layer.svg and not draft:
        deps.push_undo(f'regenerate “{layer.name}”')
    layer.pathfinding_style = {
        **style,
        'enabled': bool(data.get('enabled', style.get('enabled', True))),
        'pfm_id': pfm_id,
        'params': params,
        'status': 'generating',
        'error': '',
    }
    # wrap_progress times each stage for the log and forwards to the SSE sink,
    # so one callback feeds both the operator's progress bar and the wide event.
    on_progress = (wide.wrap_progress(deps.report_progress) if wide is not None
                   else deps.report_progress)
    paint_loader = (
        lambda field_id: project.open_layer_field_mask(layer, field_id)
        if hasattr(project, 'open_layer_field_mask')
        else project.open_field_mask(field_id)
    )
    drawing = pfm.run(img, gen_area, project.drawing_set, params, seed=seed,
                      on_progress=on_progress, paint_loader=paint_loader,
                      draft=draft)
    if wide is not None:
        try:  # logging is best-effort — never let metric extraction break generation
            wide.set(shapes=drawing.total(),
                     length_mm=round(svg_io.estimate_path_length_mm(drawing)))
        except Exception:
            pass
    _stamp_layer(project, layer, drawing, data, params, pfm_id, region,
                 style, draft)
    return drawing


def _stamp_layer(project, layer, drawing, data, params, pfm_id, region, style,
                 draft):
    """Write the run's output and provenance onto the layer."""
    svg = svg_io.to_svg(drawing)
    layer.svg = svg
    if layer.kind == 'raster':
        # The strokes live in layer-local mm: the layer keeps its raster
        # identity, size and transform, and the svg rides along with them.
        if not data.get('display_mode') and layer.display_mode == 'raster':
            layer.display_mode = 'both'
        else:
            layer.display_mode = layers.normalize_display_mode(
                data.get('display_mode') or layer.display_mode)
        layer.source = {
            **layer.source,
            'pfm_id': pfm_id,
            'params': params,
            'drawing_set': project.drawing_set.to_dict(),
        }
    else:
        # Pathfinding layers retain the geometry and raster asset they were
        # created with; the generated SVG uses that same layer-local area.
        layer.kind = 'pathfinding'
        layer.region_id = region.id if region else None
        layer.display_mode = 'pathfinding'
        layer.source = {
            **layer.source,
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
        layers.region_occlusion_mask(project, region, layer) if region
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
