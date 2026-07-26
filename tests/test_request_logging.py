"""The `http.request` wide event must report real failures and stay silent
about client hang-ups.

Both cases below run on paths in ``_LOG_SUPPRESS_PATHS``, and that is the whole
point: on a suppressed path ``_wide_event_finish`` emits nothing, so ``wide``
reaches ``_wide_event_teardown`` un-emitted and teardown is the only hook that
can log. That interaction is what used to turn every SSE disconnect into a
bogus `ERROR ... status=500 error=""` line.
"""

import logging

import pytest
from flask import Blueprint, Response, stream_with_context

from web import server
from web.app import AppComponents, create_app
from web.obslog import LOGGER_NAME


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def captured_events():
    """Collect wide events. obslog sets propagate=False, so caplog cannot see
    them — attach to the `plotter` logger directly."""
    handler = _Capture()
    log = logging.getLogger(LOGGER_NAME)
    log.addHandler(handler)
    try:
        yield handler.records
    finally:
        log.removeHandler(handler)


def _probe_app(rule, view, config=None):
    """A Flask app carrying the real request hooks but only the probe route."""
    blueprint = Blueprint("probe", __name__)
    blueprint.add_url_rule(rule, view_func=view)
    return create_app(
        config or {},
        components=AppComponents(
            blueprints=(blueprint,),
            before_request=server._wide_event_start,
            after_request=server._wide_event_finish,
            teardown_request=server._wide_event_teardown,
        ),
    )


def _for(records, path):
    return [r for r in records if getattr(r, "fields", {}).get("path") == path]


def _errors_for(records, path):
    return [r.fields for r in _for(records, path) if r.fields.get("outcome") == "error"]


def test_client_disconnect_from_the_event_stream_is_not_logged_as_an_error(
    captured_events,
):
    """Closing an SSE connection raises GeneratorExit into the response
    generator. That is a browser navigating away, not a server fault."""
    assert "/api/stream" in server._LOG_SUPPRESS_PATHS

    def stream():
        def generate():
            while True:
                yield 'data: {"t":"ping"}\n\n'

        return Response(
            stream_with_context(generate()), mimetype="text/event-stream"
        )

    app = _probe_app("/api/stream", stream)

    response = app.test_client().get("/api/stream", buffered=False)
    assert next(response.response) == b'data: {"t":"ping"}\n\n'
    response.close()  # the disconnect

    assert _errors_for(captured_events, "/api/stream") == []


def test_a_real_crash_on_a_suppressed_path_is_still_logged(captured_events):
    """Guards the fix from over-reaching: suppression is about routine volume,
    so an unhandled exception must survive it and stay identifiable."""
    assert "/api/plot/job" in server._LOG_SUPPRESS_PATHS

    def boom():
        raise RuntimeError("kaboom")

    # PROPAGATE_EXCEPTIONS re-raises before after_request runs, which is the
    # "unhandled 500" case teardown exists to catch.
    app = _probe_app("/api/plot/job", boom, {"PROPAGATE_EXCEPTIONS": True})

    with pytest.raises(RuntimeError):
        app.test_client().get("/api/plot/job")

    errors = _errors_for(captured_events, "/api/plot/job")
    assert len(errors) == 1
    assert errors[0]["status"] == 500
    assert errors[0]["error"] == "RuntimeError: kaboom"


def test_a_returned_500_on_a_suppressed_path_is_logged(captured_events):
    """Suppression is about volume, not visibility. This 500 is returned
    normally, so after_request — not teardown — has to let it through."""
    assert "/api/plot/estimate" in server._LOG_SUPPRESS_PATHS

    app = _probe_app("/api/plot/estimate", lambda: ("upstream died", 500))

    assert app.test_client().get("/api/plot/estimate").status_code == 500

    errors = _errors_for(captured_events, "/api/plot/estimate")
    assert len(errors) == 1
    assert errors[0]["status"] == 500


def test_a_failing_request_is_logged_at_error_level(captured_events):
    """`outcome=error` used to be emitted at INFO, so `grep ERROR` missed it."""
    app = _probe_app("/api/plot/estimate", lambda: ("upstream died", 500))

    app.test_client().get("/api/plot/estimate")

    assert [r.levelno for r in _for(captured_events, "/api/plot/estimate")] == [
        logging.ERROR
    ]


def test_successful_traffic_on_a_suppressed_path_stays_quiet(captured_events):
    """The noise filter still has to work — this is why the paths are listed."""
    app = _probe_app("/api/plot/estimate", lambda: ("ok", 200))

    assert app.test_client().get("/api/plot/estimate").status_code == 200

    assert _for(captured_events, "/api/plot/estimate") == []


def test_exception_text_names_the_type_when_there_is_no_message():
    """`error=""` told us nothing; the type alone identifies the failure."""
    assert server._exc_text(GeneratorExit()) == "GeneratorExit"
    assert server._exc_text(RuntimeError("kaboom")) == "RuntimeError: kaboom"
