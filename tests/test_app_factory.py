"""Flask construction is explicit while the legacy server.app stays usable."""

from web import server
from web.app import create_app


def _rules(app):
    return {
        (rule.rule, tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})))
        for rule in app.url_map.iter_rules()
        if rule.endpoint != "static"
    }


def test_factory_returns_distinct_flask_apps():
    first = create_app({"TESTING": True, "FACTORY_MARKER": "first"})
    second = create_app({"TESTING": True, "FACTORY_MARKER": "second"})

    assert first is not second
    assert first.config["FACTORY_MARKER"] == "first"
    assert second.config["FACTORY_MARKER"] == "second"


def test_factory_registers_the_complete_compatibility_route_surface():
    created = create_app({"TESTING": True})

    assert _rules(created) == _rules(server.app)
    assert ("GET",) in {
        methods for path, methods in _rules(created) if path == "/api/projects"
    }


def test_composition_surface_is_served_by_its_own_blueprint():
    """Extraction must move endpoints, not fork them.

    A route left behind in the ``routes`` catch-all still answers, so a lost URL
    is invisible until the browser hits it — check ownership, not just presence.
    """
    created = create_app({"TESTING": True})
    owners = {
        rule.rule: rule.endpoint.split(".", 1)[0]
        for rule in created.url_map.iter_rules()
    }

    for path in (
        "/api/upload",
        "/api/cavalry",
        "/api/cavalry/session",
        "/api/cavalry/reconnect",
        "/api/composition",
        "/api/composition/new-layer",
        "/api/composition/add-layer",
        "/api/composition/cavalry-layer",
        "/api/composition/undo",
        "/api/composition/layers/<layer_id>",
        "/api/composition/layers/<layer_id>/crop-to-content",
        "/api/composition/layers/<layer_id>/duplicate",
        "/api/composition/layers/<layer_id>/move",
        "/api/composition/layers/<layer_id>/raster",
        "/api/composition/layers/<layer_id>/pathfinding/generate",
    ):
        assert owners.get(path) == "composition", path


def test_blueprint_request_hooks_run_on_factory_app():
    created = create_app({"TESTING": True})
    response = created.test_client().get("/favicon.ico")

    assert response.status_code == 200
    assert response.headers["X-Request-Id"].startswith("req_")

