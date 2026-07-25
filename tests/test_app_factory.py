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


def test_blueprint_request_hooks_run_on_factory_app():
    created = create_app({"TESTING": True})
    response = created.test_client().get("/favicon.ico")

    assert response.status_code == 200
    assert response.headers["X-Request-Id"].startswith("req_")

