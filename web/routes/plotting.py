"""Plot lifecycle HTTP routes.

Worker mechanics and durable job storage remain infrastructure dependencies;
this module owns request validation, response shapes, and the lifecycle
transitions exposed to the browser.
"""

from __future__ import annotations

import json
import queue
from dataclasses import dataclass
from typing import Any, Callable

from flask import Blueprint, Response, g, jsonify, request, stream_with_context

from web.contracts import PlotJob


@dataclass(frozen=True)
class PlotRouteDeps:
    session: Any
    settings: dict
    ensure_current_svg: Callable[[], bytes | None]
    placed_polylines: Callable[..., list]
    estimate_polylines: Callable[[list, dict], dict]
    split_svg_pens: Callable[[bytes], list[dict]]
    load_job: Callable[[], dict | None]
    normalise_job: Callable[[dict | None], dict | None]
    public_job: Callable[[dict | None], PlotJob]
    create_job: Callable[[bytes, dict, dict], dict]
    delete_job: Callable[[], None]
    get_plot_thread: Callable[[], Any]
    set_plot_thread: Callable[[Any], None]
    thread_factory: Callable[..., Any]
    plot_worker: Callable[..., None]
    reset_events: Callable[..., None]
    stop_event: Any
    pen_change_event: Any
    emit: Callable[..., None]
    subscribe_events: Callable[[], Any]
    unsubscribe_events: Callable[[Any], None]


def create_plot_routes(deps: PlotRouteDeps) -> Blueprint:
    routes = Blueprint("plotting", __name__)
    session = deps.session

    def thread_alive() -> bool:
        thread = deps.get_plot_thread()
        return bool(thread and thread.is_alive())

    def prepare_worker() -> None:
        deps.reset_events("state")
        deps.stop_event.clear()
        deps.pen_change_event.clear()

    def start_worker(job):
        thread = deps.thread_factory(
            target=deps.plot_worker,
            args=(job, g.request_id),
            daemon=True,
        )
        deps.set_plot_thread(thread)
        thread.start()
        return jsonify(ok=True, job=deps.public_job(job))

    @routes.post("/api/placement")
    def placement():
        data = request.json or {}
        session.placement = {
            "x": float(data.get("x", 0)),
            "y": float(data.get("y", 0)),
        }
        return jsonify(ok=True)

    @routes.get("/api/plot/estimate")
    def estimate():
        deps.ensure_current_svg()
        if session.current_svg is None:
            return jsonify(error="No SVG loaded"), 400
        try:
            settings = deps.settings.copy()
            polylines = deps.placed_polylines(
                session.current_svg,
                settings,
                placement={"x": 0.0, "y": 0.0},
                respect_stop=False,
            )
            if not polylines:
                return jsonify(error="No paths found in SVG."), 400
            return jsonify(
                ok=True,
                **deps.estimate_polylines(polylines, settings),
            )
        except Exception as exc:
            return jsonify(error=str(exc)), 500

    @routes.get("/api/plot/job")
    def job():
        return jsonify(deps.public_job(deps.load_job()))

    @routes.get("/api/plot/pens")
    def pens():
        """Pens detected in the current drawing, in plot order."""
        deps.ensure_current_svg()
        if session.current_svg is None:
            return jsonify(error="No SVG loaded"), 400
        split = deps.split_svg_pens(session.current_svg)
        payload = [
            {
                "name": item["name"],
                "colour": item["colour"],
                "shapes": item["shapes"],
            }
            for item in split
        ]
        return jsonify(ok=True, multi=len(payload) > 1, pens=payload)

    @routes.get("/api/plot/preview-paths")
    def preview_paths():
        """Ordered machine-coordinate polylines for the preview emulator."""
        deps.ensure_current_svg()
        if session.current_svg is None:
            return jsonify(error="No SVG loaded"), 400
        try:
            settings = deps.settings.copy()
            split = deps.split_svg_pens(session.current_svg)
            # A multi-pen job plots isolated SVGs. A single-pen job plots the
            # complete composed SVG so baked crop/mask geometry is preserved.
            if len(split) > 1:
                entries = [
                    (
                        item["name"],
                        item["colour"],
                        item["svg"].encode("utf-8"),
                    )
                    for item in split
                ]
            elif split:
                entries = [
                    (split[0]["name"], split[0]["colour"], session.current_svg)
                ]
            else:
                entries = [("Pen", "#000000", session.current_svg)]

            pens_payload = []
            found_any = False
            for name, colour, svg_bytes in entries:
                polylines = deps.placed_polylines(
                    svg_bytes,
                    settings,
                    placement={"x": 0.0, "y": 0.0},
                    respect_stop=False,
                )
                paths = []
                for polyline in polylines:
                    if len(polyline) < 2:
                        continue
                    flat = []
                    for x, y in polyline:
                        flat.extend((round(float(x), 2), round(float(y), 2)))
                    paths.append(flat)
                if paths:
                    found_any = True
                pens_payload.append(
                    {"name": name, "colour": colour, "paths": paths}
                )
            if not found_any:
                return jsonify(error="No paths found in SVG."), 400
            return jsonify(ok=True, pens=pens_payload)
        except Exception as exc:
            return jsonify(error=str(exc)), 500

    @routes.post("/api/plot/confirm-pen")
    def confirm_pen():
        deps.pen_change_event.set()
        return jsonify(ok=True)

    @routes.post("/api/plot")
    def start_plot():
        with session.lock:
            deps.ensure_current_svg()
            if session.current_svg is None:
                return jsonify(error="No SVG loaded"), 400
            if thread_alive():
                return jsonify(error="Already plotting"), 400
            prepare_worker()
            job_data = deps.create_job(
                session.current_svg,
                deps.settings.copy(),
                {"x": 0.0, "y": 0.0},
            )
            return start_worker(job_data)

    @routes.post("/api/plot/resume")
    def resume_plot():
        with session.lock:
            job_data = deps.normalise_job(deps.load_job())
            public = deps.public_job(job_data)
            if not public.get("exists"):
                return jsonify(error="No saved plot job"), 404
            if not public.get("resumable"):
                return jsonify(error="Saved plot job is not resumable"), 400
            if thread_alive():
                return jsonify(error="Already plotting"), 400
            prepare_worker()
            return start_worker(job_data)

    @routes.post("/api/plot/discard")
    def discard_plot():
        if thread_alive():
            return jsonify(error="Cannot discard while plotting"), 400
        deps.delete_job()
        return jsonify(ok=True)

    @routes.post("/api/stop")
    def stop_plot():
        deps.stop_event.set()
        deps.emit("state", state="idle")
        deps.emit("log", msg="Stopped by user.")
        return jsonify(ok=True)

    @routes.get("/api/stream")
    def stream():
        def generate():
            subscriber = deps.subscribe_events()
            try:
                while True:
                    try:
                        event = subscriber.get(timeout=15)
                        yield f"data: {json.dumps(event)}\n\n"
                    except queue.Empty:
                        yield 'data: {"t":"ping"}\n\n'
            finally:
                deps.unsubscribe_events(subscriber)

        return Response(
            stream_with_context(generate()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return routes
