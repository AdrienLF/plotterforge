"""The composition blueprint's HTTP contract, and its independence from web.server.

Most of these build the blueprint on a bare Flask app with fake dependencies —
no ``web.server`` import at all. That is the point of the extraction: request
parsing, status codes and response shapes are testable without dragging in
settings files, the serial port, or the process-singleton Session. Behavioural
coverage of what the injected dependencies *do* stays with the suites that own
them (test_cavalry_bridge, test_undo, test_composition, test_operation_guard).

The one test that does use the real application is the project-transition guard
during a generate, because that races the real operation registry.
"""

import io
import threading
import unittest

from flask import Flask, g

from engine.composition import Composition
from web.routes.composition import (
    CompositionRouteDeps,
    create_composition_routes,
)
from web.services import pathfinding

LAYER_A = """<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">
  <path d="M0 0 L10 0"/>
</svg>"""


class FakeProject:
    def __init__(self):
        self.id = "blueprint-test"
        self.composition = Composition()
        self.pfm_id = "voronoi_stippling"
        self.saves = 0
        self.regions = {}

    def save_composition_layers(self):
        self.saves += 1

    def get_region(self, region_id):
        return self.regions.get(region_id)

    def clone_layer_image(self, source, target):
        target.image_path = f"layers/{target.id}.png"
        return True


class FakeSession:
    def __init__(self):
        self.project = FakeProject()
        self.dirty = False
        self.cavalry_pending = None
        self.cavalry_dismissed = None
        self.undo_stacks = {}


class FakeDrawing:
    """Minimal stand-in for engine.Drawing, enough for the stats block."""

    layers = ()

    def total(self):
        return 7


class BlueprintHarness:
    """A composition blueprint wired to fakes, plus the knobs a test needs."""

    def __init__(self, generate=None):
        self.session = FakeSession()
        self.emitted = []
        self.undo_labels = []
        self.generate_calls = []
        self.generate = generate or self._default_generate

        deps = CompositionRouteDeps(
            session=self.session,
            composition_payload=lambda project=None: (
                project or self.session.project
            ).composition.to_dict(include_svg=True),
            mark_composition_dirty=self._mark_dirty,
            replace_selected_layer=self._replace_selected,
            push_undo=self.undo_labels.append,
            emit=lambda t, **kw: self.emitted.append((t, kw)),
            generate_pathfinding=self._generate,
        )
        app = Flask(__name__)
        # The generate route correlates its worker event to the request. The
        # real application sets this in its wide-event before_request hook.
        app.before_request(lambda: setattr(g, "request_id", "req_test"))
        app.register_blueprint(create_composition_routes(deps))
        self.client = app.test_client()

    # -- injected dependencies ------------------------------------------------
    def _mark_dirty(self):
        self.session.dirty = True

    def _replace_selected(self, svg, name, kind, source):
        return self.session.project.composition.add_layer(svg, name, kind, source)

    def _default_generate(self, layer_id, data, wide=None):
        """Stand in for the service's success path, persistence included."""
        layer = next((l for l in self.session.project.composition.layers
                      if l.id == layer_id), None)
        if layer is None:
            raise pathfinding.UnknownLayer("Unknown layer")
        drawing = FakeDrawing()
        self.session.project.save_composition_layers()
        self.session.dirty = True
        return pathfinding.PathfindingResult(
            drawing=drawing, layer=layer, project=self.session.project)

    def _generate(self, layer_id, data, wide=None):
        self.generate_calls.append((layer_id, data))
        return self.generate(layer_id, data, wide=wide)

    # -- helpers --------------------------------------------------------------
    def add_layer(self, name="Layer", kind="svg"):
        return self.session.project.composition.add_layer(LAYER_A, name, kind, {})

    def settle(self):
        """Forget bookkeeping from setup so a test asserts only its own effects."""
        self.session.project.saves = 0
        self.session.dirty = False


class CompositionPayloadTest(unittest.TestCase):
    def setUp(self):
        self.h = BlueprintHarness()

    def test_get_returns_the_layer_stack(self):
        layer = self.h.add_layer("Sketch")

        response = self.h.client.get("/api/composition")

        self.assertEqual(response.status_code, 200)
        layers = response.get_json()["composition"]["layers"]
        self.assertEqual([l["id"] for l in layers], [layer.id])
        self.assertEqual(layers[0]["name"], "Sketch")

    def test_get_invalidates_the_composed_svg_without_saving(self):
        self.h.add_layer()
        self.h.settle()

        self.h.client.get("/api/composition")

        self.assertTrue(self.h.session.dirty)
        self.assertEqual(self.h.session.project.saves, 0,
                         "a read must not write the project")

    def test_upload_rejects_non_svg(self):
        missing = self.h.client.post("/api/upload", data={},
                                     content_type="multipart/form-data")
        wrong = self.h.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(b"nope"), "art.png")},
            content_type="multipart/form-data",
        )

        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.get_json()["error"], "No file")
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(wrong.get_json()["error"], "SVG files only")


class UnknownLayerTest(unittest.TestCase):
    """Every per-layer route must 404 rather than 500 on a stale layer id.

    The SPA holds layer ids across project switches and undo, so this is a
    routine client state, not a corrupt request.
    """

    def setUp(self):
        self.h = BlueprintHarness()

    def test_layer_routes_404_on_a_missing_id(self):
        cases = [
            ("PATCH", "/api/composition/layers/nope", {"json": {"name": "x"}}),
            ("DELETE", "/api/composition/layers/nope", {}),
            ("POST", "/api/composition/layers/nope/duplicate", {}),
            ("POST", "/api/composition/layers/nope/crop-to-content", {}),
            ("GET", "/api/composition/layers/nope/raster", {}),
            ("POST", "/api/composition/layers/nope/pathfinding/generate",
             {"json": {}}),
        ]
        for method, path, kwargs in cases:
            with self.subTest(method=method, path=path):
                response = self.h.client.open(path, method=method, **kwargs)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.get_json()["error"], "Unknown layer")

    def test_move_rejects_an_impossible_reorder(self):
        layer = self.h.add_layer()

        response = self.h.client.post(
            f"/api/composition/layers/{layer.id}/move", json={"direction": 1})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "Cannot move layer")

    def test_unknown_region_on_patch_is_404(self):
        layer = self.h.add_layer()

        response = self.h.client.patch(
            f"/api/composition/layers/{layer.id}", json={"region_id": "ghost"})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "Unknown region")


class MutationPersistenceTest(unittest.TestCase):
    """Every mutation persists layers *and* invalidates the composed SVG.

    Doing only the first is how an edit ends up saved but previewed stale.
    """

    def setUp(self):
        self.h = BlueprintHarness()

    def _assert_committed(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(self.h.session.project.saves, 1)
        self.assertTrue(self.h.session.dirty)

    def test_patch_applies_transform_and_commits(self):
        layer = self.h.add_layer()
        self.h.settle()

        response = self.h.client.patch(
            f"/api/composition/layers/{layer.id}",
            json={"name": "Renamed", "x": 12.5, "scale": 2.0, "visible": False,
                  "rotation": 400.0},
        )

        self._assert_committed(response)
        self.assertEqual(layer.name, "Renamed")
        self.assertEqual(layer.x, 12.5)
        self.assertEqual(layer.scale, 2.0)
        self.assertFalse(layer.visible)
        self.assertEqual(layer.rotation, 40.0, "rotation wraps into 0..360")

    def test_patch_clamps_scale_to_a_visible_minimum(self):
        layer = self.h.add_layer()

        self.h.client.patch(f"/api/composition/layers/{layer.id}",
                            json={"scale": 0.0})

        self.assertEqual(layer.scale, 0.01)

    def test_patch_rejects_an_unknown_display_mode(self):
        layer = self.h.add_layer()
        self.h.settle()

        response = self.h.client.patch(
            f"/api/composition/layers/{layer.id}", json={"display_mode": "wat"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("wat", response.get_json()["error"])
        self.assertEqual(self.h.session.project.saves, 0,
                         "a rejected patch must not persist a partial edit")

    def test_vector_layer_rejects_raster_display_modes(self):
        layer = self.h.add_layer()
        self.h.settle()

        for mode in ("raster", "both"):
            with self.subTest(mode=mode):
                response = self.h.client.patch(
                    f"/api/composition/layers/{layer.id}",
                    json={"display_mode": mode},
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.get_json()["error"],
                    "Vector layer supports paths only",
                )
        self.assertEqual(self.h.session.project.saves, 0)

    def test_patch_validates_mask_shape(self):
        layer = self.h.add_layer()

        response = self.h.client.patch(
            f"/api/composition/layers/{layer.id}",
            json={"mask": {"type": "ellipse", "cx": 1, "cy": 2, "rx": 3, "ry": 4}},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(layer.mask,
                         {"type": "ellipse", "cx": 1.0, "cy": 2.0,
                          "rx": 3.0, "ry": 4.0})

    def test_delete_snapshots_undo_then_commits(self):
        layer = self.h.add_layer("Doomed")
        self.h.settle()

        response = self.h.client.delete(f"/api/composition/layers/{layer.id}")

        self._assert_committed(response)
        self.assertEqual(self.h.undo_labels, ["delete “Doomed”"])
        self.assertEqual(self.h.session.project.composition.layers, [])

    def test_duplicate_commits_a_second_layer(self):
        layer = self.h.add_layer()
        self.h.settle()

        response = self.h.client.post(
            f"/api/composition/layers/{layer.id}/duplicate")

        self._assert_committed(response)
        self.assertEqual(len(self.h.session.project.composition.layers), 2)

    def test_move_commits_a_reorder(self):
        first = self.h.add_layer("first")
        self.h.add_layer("second")
        self.h.settle()

        response = self.h.client.post(
            f"/api/composition/layers/{first.id}/move", json={"direction": 1})

        self._assert_committed(response)
        self.assertEqual(
            [l.name for l in self.h.session.project.composition.layers],
            ["second", "first"])

    def test_new_layer_clears_the_selection(self):
        layer = self.h.add_layer()
        self.h.session.project.composition.selected_layer_id = layer.id
        self.h.settle()

        response = self.h.client.post("/api/composition/new-layer")

        self._assert_committed(response)
        self.assertIsNone(self.h.session.project.composition.selected_layer_id)

    def test_add_layer_creates_a_page_sized_pathfinding_layer(self):
        source = self.h.add_layer("Raster", "raster")
        source.image_path = f"layers/{source.id}.png"
        source.width = self.h.session.project.composition.page["width"]
        source.height = self.h.session.project.composition.page["height"]
        self.h.settle()

        response = self.h.client.post(
            "/api/composition/add-layer",
            json={"name": "  ", "source_layer_id": source.id},
        )

        self._assert_committed(response)
        layer = self.h.session.project.composition.layers[-1]
        page = self.h.session.project.composition.page
        self.assertEqual(layer.kind, "pathfinding")
        self.assertEqual(layer.name, "Layer 2", "blank names get a positional one")
        self.assertEqual((layer.width, layer.height),
                         (page["width"], page["height"]))
        self.assertEqual(layer.source["raster_source_layer_id"], source.id)
        self.assertTrue(layer.image_path)

    def test_add_layer_rejects_a_missing_raster_source_without_mutation(self):
        self.h.settle()

        response = self.h.client.post(
            "/api/composition/add-layer",
            json={},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json()["error"],
            "Path-finding layer requires a raster source",
        )
        self.assertEqual(self.h.session.project.composition.layers, [])
        self.assertEqual(self.h.session.project.saves, 0)
        self.assertFalse(self.h.session.dirty)

    def test_add_generator_layer_creates_a_selected_page_sized_blank(self):
        self.h.settle()

        response = self.h.client.post(
            "/api/composition/generator-layer",
            json={
                "generator_id": "spokes_and_circles",
                "params": {"page_width": "40"},
            },
        )

        self._assert_committed(response)
        layer, = self.h.session.project.composition.layers
        page = self.h.session.project.composition.page
        self.assertEqual(layer.kind, "generate")
        self.assertEqual(layer.name, "Spokes & Circles")
        self.assertEqual((layer.width, layer.height),
                         (page["width"], page["height"]))
        self.assertEqual(
            self.h.session.project.composition.selected_layer_id,
            layer.id,
        )
        self.assertEqual(layer.source["generator_id"], "spokes_and_circles")
        self.assertEqual(layer.source["params"]["page_width"], 40.0)
        self.assertFalse(layer.source["generated"])
        self.assertEqual(layer.image_path, "")
        self.assertNotRegex(
            layer.svg,
            r"<(?:path|line|polyline|polygon|circle|ellipse|rect)\b",
        )

    def test_add_generator_layer_rejects_unknown_generator_without_mutation(self):
        self.h.settle()

        response = self.h.client.post(
            "/api/composition/generator-layer",
            json={"generator_id": "not-installed"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "Unknown generator")
        self.assertEqual(self.h.session.project.composition.layers, [])
        self.assertEqual(self.h.session.project.saves, 0)
        self.assertFalse(self.h.session.dirty)

    def test_crop_to_content_reports_an_empty_layer(self):
        blank = self.h.session.project.composition.add_layer(
            '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" '
            'viewBox="0 0 10 10"></svg>', "Empty", "svg", {})
        self.h.settle()

        response = self.h.client.post(
            f"/api/composition/layers/{blank.id}/crop-to-content")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"],
                         "Layer has no content to crop")
        self.assertEqual(self.h.session.project.saves, 0)


class UndoRouteTest(unittest.TestCase):
    def setUp(self):
        self.h = BlueprintHarness()

    def test_undo_restores_the_snapshotted_composition(self):
        layer = self.h.add_layer("Restore me")
        snapshot = self.h.session.project.composition.to_dict(include_svg=True)
        self.h.session.undo_stacks[self.h.session.project.id] = [
            {"label": "delete “Restore me”", "composition": snapshot}]
        self.h.session.project.composition = Composition()
        self.h.settle()

        response = self.h.client.post("/api/composition/undo")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["undone"], "delete “Restore me”")
        self.assertEqual(
            [l.name for l in self.h.session.project.composition.layers],
            ["Restore me"])
        self.assertEqual(self.h.session.project.saves, 1)
        self.assertTrue(self.h.session.dirty)
        self.assertEqual(self.h.session.undo_stacks[self.h.session.project.id],
                         [], "an applied snapshot is popped, not replayed")

    def test_undo_with_an_empty_stack_is_a_clean_400(self):
        response = self.h.client.post("/api/composition/undo")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "Nothing to undo")


class CavalrySessionRouteTest(unittest.TestCase):
    """Request-level contract of the bridge. The frame-binding behaviour it
    guards lives in test_cavalry_bridge."""

    def setUp(self):
        self.h = BlueprintHarness()

    def test_frame_without_a_capture_layer_is_parked_and_announced(self):
        response = self.h.client.post(
            "/api/cavalry", data=LAYER_A, content_type="image/svg+xml",
            headers={"X-Cavalry-Session": "s1"})

        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.get_json()["pending"])
        self.assertEqual(self.h.session.cavalry_pending["session"], "s1")
        self.assertEqual([t for t, _ in self.h.emitted], ["cavalry_session"])

    def test_non_svg_and_malformed_bodies_are_rejected(self):
        not_svg = self.h.client.post("/api/cavalry", data="hello",
                                     content_type="text/plain")
        malformed = self.h.client.post("/api/cavalry", data="<svg><path</svg>",
                                       content_type="image/svg+xml")

        self.assertEqual(not_svg.status_code, 400)
        self.assertEqual(malformed.status_code, 400)
        self.assertIn("Unparseable SVG", malformed.get_json()["error"])
        self.assertIsNone(self.h.session.cavalry_pending)

    def test_decision_requires_a_known_action_and_a_parked_frame(self):
        bad_action = self.h.client.post("/api/cavalry/session",
                                        json={"action": "explode"})
        self.assertEqual(bad_action.status_code, 400)

        no_pending = self.h.client.post("/api/cavalry/session",
                                        json={"action": "new"})
        self.assertEqual(no_pending.status_code, 409)
        self.assertEqual(no_pending.get_json()["error"],
                         "No pending Cavalry session")

    def test_dismiss_silences_the_session_without_touching_the_project(self):
        self.h.client.post("/api/cavalry", data=LAYER_A,
                           content_type="image/svg+xml",
                           headers={"X-Cavalry-Session": "s1"})
        self.h.settle()

        response = self.h.client.post("/api/cavalry/session",
                                      json={"action": "dismiss"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.h.session.cavalry_dismissed, "s1")
        self.assertIsNone(self.h.session.cavalry_pending)
        self.assertEqual(self.h.session.project.saves, 0,
                         "ignoring a frame must not write the project")

    def test_reconnect_rejects_a_layer_that_is_not_a_cavalry_layer(self):
        plain = self.h.add_layer()

        response = self.h.client.post("/api/cavalry/reconnect",
                                      json={"layer_id": plain.id})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "No such Cavalry layer")


class PathfindingGenerateRouteTest(unittest.TestCase):
    """HTTP translation of the path-finding service.

    The service raises; the route decides what each failure looks like over the
    wire. Nothing here runs a PFM — see test_pathfinding_service for that.
    """

    def test_success_reports_stats_from_the_captured_project(self):
        h = BlueprintHarness()
        layer = h.add_layer()
        h.settle()

        response = h.client.post(
            f"/api/composition/layers/{layer.id}/pathfinding/generate",
            json={"pfm_id": "voronoi_stippling"})

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["stats"]["total"], 7)
        self.assertEqual(payload["stats"]["per_pen"], [])
        self.assertEqual([l["id"] for l in payload["composition"]["layers"]],
                         [layer.id])
        called_id, data = h.generate_calls[0]
        self.assertEqual(called_id, layer.id)
        self.assertEqual(data["pfm_id"], "voronoi_stippling")

    def test_each_service_failure_keeps_its_own_status(self):
        cases = [
            (pathfinding.UnknownLayer, 404),
            (pathfinding.NoSourceImage, 400),
            (pathfinding.UnknownPfm, 400),
            (pathfinding.UnknownRegion, 404),
            (pathfinding.SourceImageUnavailable, 404),
            (pathfinding.ProjectChanged, 409),
            (pathfinding.GenerationFailed, 500),
        ]
        for error, status in cases:
            with self.subTest(error=error.__name__):
                h = BlueprintHarness()
                layer = h.add_layer()
                h.generate = lambda *a, project=h.session.project, **k: (
                    _raise(error("boom", project)))

                response = h.client.post(
                    f"/api/composition/layers/{layer.id}/pathfinding/generate",
                    json={})

                self.assertEqual(response.status_code, status)
                self.assertEqual(response.get_json()["error"], "boom")

    def test_a_failure_still_returns_the_composition_it_ran_against(self):
        h = BlueprintHarness()
        layer = h.add_layer()
        ran_against = h.session.project
        h.generate = lambda *a, **k: _raise(
            pathfinding.UnknownRegion("Unknown region 'r1'", ran_against))
        # The user switched away while the run was failing.
        h.session.project = FakeProject()

        response = h.client.post(
            f"/api/composition/layers/{layer.id}/pathfinding/generate", json={})

        payload = response.get_json()
        self.assertEqual(response.status_code, 404)
        self.assertEqual([l["id"] for l in payload["composition"]["layers"]],
                         [layer.id],
                         "the answer describes the project the request was about")

    def test_an_unknown_layer_answers_without_a_composition(self):
        h = BlueprintHarness()
        h.generate = lambda *a, **k: _raise(pathfinding.UnknownLayer("Unknown layer"))

        response = h.client.post(
            "/api/composition/layers/nope/pathfinding/generate", json={})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json(), {"error": "Unknown layer"})


def _raise(exc):
    raise exc


class GenerateBlocksProjectTransitionTest(unittest.TestCase):
    """A generate in flight is a synchronous operation: switching projects under
    it is what corrupted the layer stack, so the guard must see it."""

    def setUp(self):
        from web import server
        from web.services import pathfinding as service

        self.server = server
        self.service = service
        self.client = server.app.test_client()
        self.original_run = service._run
        self.entered = threading.Event()
        self.release = threading.Event()

    def tearDown(self):
        self.release.set()
        self.service._run = self.original_run
        self.server.SESSION._operations.clear()

    def test_switch_is_refused_while_a_generate_holds_the_project(self):
        server = self.server
        layer = server.SESSION.project.composition.add_layer(
            LAYER_A, "Generating", "pathfinding", {})

        def blocking_run(session, project, layer, data, deps, wide):
            self.entered.set()
            self.release.wait(timeout=5)
            raise self.service.UnknownPfm("cancelled")

        self.service._run = blocking_run
        worker = threading.Thread(
            target=lambda: self.client.post(
                f"/api/composition/layers/{layer.id}/pathfinding/generate",
                json={}),
            daemon=True,
        )
        worker.start()
        self.assertTrue(self.entered.wait(timeout=5), "generate never started")

        blocked = self.client.post("/api/projects", json={"name": "Elsewhere"})

        self.assertEqual(blocked.status_code, 409)
        self.assertIn("blocked", blocked.get_json()["error"])
        self.release.set()
        worker.join(timeout=5)
        server.SESSION.project.composition.delete_layer(layer.id)


if __name__ == "__main__":
    unittest.main()
