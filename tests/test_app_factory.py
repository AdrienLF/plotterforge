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


def _owners(app):
    return {
        rule.rule: rule.endpoint.split(".", 1)[0]
        for rule in app.url_map.iter_rules()
    }


def test_composition_surface_is_served_by_its_own_blueprint():
    """Extraction must move endpoints, not fork them.

    A route left behind in the ``routes`` catch-all still answers, so a lost URL
    is invisible until the browser hits it — check ownership, not just presence.
    """
    owners = _owners(create_app({"TESTING": True}))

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
        "/api/composition/layers/<layer_id>/thumbnail",
        "/api/composition/layers/<layer_id>/pathfinding/generate",
    ):
        assert owners.get(path) == "composition", path


def test_segmentation_surface_is_served_by_its_own_blueprint():
    owners = _owners(create_app({"TESTING": True}))

    for path in (
        "/api/image",
        "/api/source-image",
        "/api/segmentation/status",
        "/api/segmentation/model",
        "/api/segmentation/predict",
        "/api/regions",
        "/api/regions/<region_id>",
        "/api/regions/<region_id>/mask",
        "/api/fields",
        "/api/fields/<fid>",
        "/api/fields/<fid>.png",
        # Lives under the composition prefix because the SPA asks for it while
        # editing a layer, but the work is raster: it belongs to segmentation.
        "/api/composition/layers/<layer_id>/field-preview",
    ):
        assert owners.get(path) == "segmentation", path


def test_library_surface_is_served_by_its_own_blueprint():
    owners = _owners(create_app({"TESTING": True}))

    for path in (
        "/api/tessellations",
        "/api/tessellations/sessions",
        "/api/tessellations/sessions/<session_id>/states/<int:index>",
        "/api/tessellations/sessions/<session_id>/finalize",
        "/api/shapes",
        "/api/shapes/sessions",
        "/api/shapes/sessions/<session_id>/states/<int:index>",
        "/api/shapes/sessions/<session_id>/finalize",
        # Shadows the whole /static/pfm-previews/ prefix so installed patterns
        # can serve their own previews; builtins fall through to static files.
        "/static/pfm-previews/<pattern_id>.png",
    ):
        assert owners.get(path) == "libraries", path


def test_generation_surface_is_served_by_its_own_blueprint():
    owners = _owners(create_app({"TESTING": True}))

    for path in (
        "/api/pfm/list",
        "/api/pfm/<pfm_id>/schema",
        "/api/generate/list",
        "/api/generate/<gid>/schema",
        "/api/generate",
    ):
        assert owners.get(path) == "generation", path


def test_artifact_surface_is_served_by_its_own_blueprint():
    owners = _owners(create_app({"TESTING": True}))

    for path in (
        "/api/area",
        "/api/pens",
        "/api/pens/library/<name>",
        "/api/versions",
        "/api/versions/<vid>",
        "/api/versions/<vid>/load",
        "/api/versions/<vid>/move",
        "/api/versions/clear",
        "/api/version-thumb/<vid>",
        "/api/export",
        "/api/export/cancel",
    ):
        assert owners.get(path) == "artifacts", path


def test_the_catch_all_blueprint_serves_only_the_spa_shell():
    """web.server's own blueprint is down to what the browser loads first.

    Every API family now lives in its own module. A new route appearing here is
    a signal that it was added to the compatibility module rather than to
    whichever blueprint owns its subject.
    """
    owners = _owners(create_app({"TESTING": True}))

    assert {path for path, owner in owners.items() if owner == "routes"} == {
        "/",
        "/favicon.ico",
    }


def test_blueprint_request_hooks_run_on_factory_app():
    created = create_app({"TESTING": True})
    response = created.test_client().get("/favicon.ico")

    assert response.status_code == 200
    assert response.headers["X-Request-Id"].startswith("req_")
