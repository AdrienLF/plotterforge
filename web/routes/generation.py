"""The catalogue of things that can draw, and starting a generator run.

Two registries answer here. Path-finding models trace a source image; generators
build a drawing from rules alone. They are separate pipelines with separate
schemas, but the SPA browses both the same way — list, then fetch one schema to
build its parameter form — so their read endpoints belong side by side.

Only the generator can be *started* from this module, and unlike path finding it
runs on a background thread and reports over the event stream. That asymmetry is
deliberate and long-standing; see the README on why per-layer path finding stays
synchronous.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from flask import Blueprint, g, jsonify, request

from engine import accel
from engine.generate import GENERATORS, get_generator, list_generators
from engine.params import schema_json
from engine.pfm import REGISTRY, get as get_pfm, list_pfms


@dataclass(frozen=True)
class GenerationRouteDeps:
    session: Any
    # The generator worker and the thread it runs on. Held in web.server
    # because the project-transition guard inspects the same thread.
    get_process_thread: Callable[[], Any]
    set_process_thread: Callable[[Any], None]
    thread_factory: Callable[..., Any]
    generate_worker: Callable[..., None]
    # Drops the cached 'proc' event so a new run does not replay the last one's
    # completion to a subscriber that connects mid-run.
    reset_proc_events: Callable[[], None]


def create_generation_routes(deps: GenerationRouteDeps) -> Blueprint:
    routes = Blueprint("generation", __name__)
    session = deps.session

    # ── path-finding model catalogue ────────────────────────────────────────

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

    # ── generators (rule-based drawing, no input image) ─────────────────────

    @routes.route('/api/generate/list')
    def api_generate_list():
        return jsonify(generators=list_generators())

    @routes.route('/api/generate/<gid>/schema')
    def api_generate_schema(gid):
        if gid not in GENERATORS:
            return jsonify(error='Unknown generator'), 404
        generator = get_generator(gid)
        payload = {'id': generator['id'], 'name': generator['name'],
                   'params': schema_json(generator['params'])}
        for key in ('editor', 'defaults', 'shape_types'):
            if key in generator:
                payload[key] = generator[key]
        return jsonify(payload)

    @routes.route('/api/generate', methods=['POST'])
    def api_generate():
        # The session lock is held across the busy check and the thread start so
        # two clicks cannot both find the previous run finished and start two
        # workers writing into the same composition layer.
        with session.lock:
            data = request.json or {}
            gid = data.get('generator_id')
            if gid not in GENERATORS:
                return jsonify(error='Unknown generator'), 400
            thread = deps.get_process_thread()
            if thread and thread.is_alive():
                return jsonify(error='Already busy'), 409
            params = data.get('params') or {}
            seed = int(data.get('seed', params.get('seed', 0)) or 0)
            deps.reset_proc_events()
            worker = deps.thread_factory(
                target=deps.generate_worker,
                args=(gid, params, seed, g.request_id),
                daemon=True,
            )
            deps.set_process_thread(worker)
            worker.start()
            return jsonify(ok=True)

    return routes
