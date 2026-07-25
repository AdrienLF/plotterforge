"""The plotting blueprint owns HTTP lifecycle without owning worker state."""

from queue import Queue
from types import SimpleNamespace
from threading import Event, RLock

from flask import Flask, g

from web.routes.plotting import PlotRouteDeps, create_plot_routes


class FakeThread:
    def __init__(self, *, target, args, daemon):
        self.target = target
        self.args = args
        self.daemon = daemon
        self.started = False

    def start(self):
        self.started = True

    def is_alive(self):
        return self.started


def _plot_app(*, saved_job=None):
    state = SimpleNamespace(thread=None, calls=[], unsubscribed=[])
    session = SimpleNamespace(
        current_svg=b"<svg/>",
        placement={"x": 0.0, "y": 0.0},
        lock=RLock(),
    )
    stop_event = Event()
    pen_change_event = Event()
    stop_event.set()
    pen_change_event.set()
    event_queue = Queue()

    def plot_worker(*_args):
        raise AssertionError("fake threads must not execute the worker")

    def create_job(svg, settings, placement):
        state.calls.append(("create", svg, settings, placement))
        return {"id": "job-new", "status": "queued"}

    def public_job(job):
        if job is None:
            return {"exists": False, "resumable": False}
        return {
            "exists": True,
            "id": job["id"],
            "resumable": job.get("status") in {"queued", "stopped"},
        }

    def set_thread(thread):
        state.thread = thread

    def emit(event, **payload):
        state.calls.append(("emit", event, payload))

    deps = PlotRouteDeps(
        session=session,
        settings={"copies": 1},
        ensure_current_svg=lambda: session.current_svg,
        placed_polylines=lambda *_args, **_kwargs: [[(0, 0), (1, 1)]],
        estimate_polylines=lambda *_args: {"distance_mm": 1},
        split_svg_pens=lambda _svg: [],
        load_job=lambda: saved_job,
        normalise_job=lambda job: job,
        public_job=public_job,
        create_job=create_job,
        delete_job=lambda: state.calls.append(("delete",)),
        get_plot_thread=lambda: state.thread,
        set_plot_thread=set_thread,
        thread_factory=FakeThread,
        plot_worker=plot_worker,
        reset_events=lambda *events: state.calls.append(("reset", events)),
        stop_event=stop_event,
        pen_change_event=pen_change_event,
        emit=emit,
        subscribe_events=lambda: event_queue,
        unsubscribe_events=lambda subscriber: state.unsubscribed.append(subscriber),
    )

    app = Flask(__name__)
    app.config["TESTING"] = True

    @app.before_request
    def add_request_id():
        g.request_id = "req_test"

    app.register_blueprint(create_plot_routes(deps))
    return app, session, state, stop_event, pen_change_event, event_queue


def test_start_plot_prepares_and_publishes_worker_through_dependencies():
    app, _session, state, stop_event, pen_change_event, _events = _plot_app()

    response = app.test_client().post("/api/plot")

    assert response.status_code == 200
    assert response.get_json()["job"]["id"] == "job-new"
    assert state.calls[:2] == [
        ("reset", ("state",)),
        ("create", b"<svg/>", {"copies": 1}, {"x": 0.0, "y": 0.0}),
    ]
    assert not stop_event.is_set()
    assert not pen_change_event.is_set()
    assert state.thread.started
    assert state.thread.args == ({"id": "job-new", "status": "queued"}, "req_test")

    duplicate = app.test_client().post("/api/plot")
    assert duplicate.status_code == 400
    assert duplicate.get_json()["error"] == "Already plotting"


def test_resume_discard_and_stop_use_shared_lifecycle_state():
    saved = {"id": "job-saved", "status": "stopped"}
    app, _session, state, stop_event, _pen_event, _events = _plot_app(
        saved_job=saved
    )
    client = app.test_client()

    resumed = client.post("/api/plot/resume")
    assert resumed.status_code == 200
    assert state.thread.args == (saved, "req_test")

    blocked = client.post("/api/plot/discard")
    assert blocked.status_code == 400

    state.thread = None
    assert client.post("/api/plot/discard").status_code == 200
    assert ("delete",) in state.calls

    assert client.post("/api/stop").status_code == 200
    assert stop_event.is_set()
    assert ("emit", "state", {"state": "idle"}) in state.calls
    assert ("emit", "log", {"msg": "Stopped by user."}) in state.calls


def test_event_stream_unsubscribes_when_client_disconnects():
    app, _session, state, _stop_event, _pen_event, events = _plot_app()
    events.put({"t": "state", "state": "drawing"})

    response = app.test_client().get("/api/stream", buffered=False)

    assert response.headers["Cache-Control"] == "no-cache"
    assert next(response.response) == b'data: {"t": "state", "state": "drawing"}\n\n'
    response.close()
    assert state.unsubscribed == [events]
