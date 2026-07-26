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

import contextlib
import io
import threading
import unittest

from flask import Flask, g

from engine.composition import Composition
from web.routes.composition import (
    CompositionRouteDeps,
    create_composition_routes,
)

LAYER_A = """<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">
  <path d="M0 0 L10 0"/>
</svg>"""


class FakeProject:
    def __init__(self):
        self.id = "blueprint-test"
        self.composition = Composition()
        self.saves = 0
        self.regions = {}

    def save_composition_layers(self):
        self.saves += 1

    def get_region(self, region_id):
        return self.regions.get(region_id)


class FakeSession:
    def __init__(self):
        self.project = FakeProject()
        self.drawing = None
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
        self.generate = generate or (lambda *a, **k: (FakeDrawing(), None))

        deps = CompositionRouteDeps(
            session=self.session,
            composition_payload=lambda project=None: (
                project or self.session.project
            ).composition.to_dict(include_svg=True),
            mark_composition_dirty=self._mark_dirty,
            replace_selected_layer=self._replace_selected,
            push_undo=self.undo_labels.append,
            emit=lambda t, **kw: self.emitted.append((t, kw)),
            normalize_display_mode=self._normalize_display_mode,
            normalize_pathfinding_style=lambda value=None: dict(value or {}),
            mark_style_stale=lambda layer: None,
            region_occlusion_mask=lambda region, layer, project=None: {
                "type": "rect", "x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0,
            },
            generate_pathfinding=self._generate,
            track_operation=self._track_operation,
            operation_project_changed=lambda project: (
                project is not self.session.project),
            save_layers_if_current=self._save_if_current,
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

    @staticmethod
    def _normalize_display_mode(value):
        mode = str(value or "pathfinding")
        if mode not in {"raster", "pathfinding", "both"}:
            raise ValueError(f"Unknown display mode: {mode!r}")
        return mode

    def _generate(self, layer, data, wide=None, project=None):
        self.generate_calls.append((layer, data, project))
        return self.generate(layer, data, wide=wide, project=project)

    @contextlib.contextmanager
    def _track_operation(self):
        yield self.session.project

    def _save_if_current(self, project):
        if project is not self.session.project:
            return False
        project.save_composition_layers()
        return True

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
        self.h.settle()

        response = self.h.client.post("/api/composition/add-layer",
                                      json={"name": "  "})

        self._assert_committed(response)
        layer, = self.h.session.project.composition.layers
        page = self.h.session.project.composition.page
        self.assertEqual(layer.kind, "pathfinding")
        self.assertEqual(layer.name, "Layer 1", "blank names get a positional one")
        self.assertEqual((layer.width, layer.height),
                         (page["width"], page["height"]))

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
    """HTTP translation of the generate operation: the route owns status codes,
    the service owns the run."""

    def test_success_commits_and_reports_stats(self):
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
        self.assertEqual(h.session.project.saves, 1)
        self.assertTrue(h.session.dirty)
        self.assertIsInstance(h.session.drawing, FakeDrawing)
        _, data, project = h.generate_calls[0]
        self.assertEqual(data["pfm_id"], "voronoi_stippling")
        self.assertIs(project, h.session.project,
                      "the run is bound to the project captured at entry")

    def test_domain_error_keeps_its_status_and_returns_the_composition(self):
        h = BlueprintHarness(
            generate=lambda *a, **k: (None, ("Unknown region 'r1'", 404)))
        layer = h.add_layer()
        h.settle()

        response = h.client.post(
            f"/api/composition/layers/{layer.id}/pathfinding/generate", json={})

        self.assertEqual(response.status_code, 404)
        payload = response.get_json()
        self.assertEqual(payload["error"], "Unknown region 'r1'")
        self.assertEqual(len(payload["composition"]["layers"]), 1,
                         "a failed run must not drop the existing artwork")
        self.assertEqual(layer.pathfinding_style["status"], "error")
        self.assertEqual(h.session.project.saves, 1,
                         "the error state is persisted so the badge survives a reload")

    def test_an_exception_becomes_a_500_with_a_non_empty_message(self):
        def boom(*args, **kwargs):
            raise ValueError()   # stringifies to ""

        h = BlueprintHarness(generate=boom)
        layer = h.add_layer()

        response = h.client.post(
            f"/api/composition/layers/{layer.id}/pathfinding/generate", json={})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()["error"],
                         "ValueError during path finding")
        self.assertEqual(layer.pathfinding_style["error"],
                         "ValueError during path finding")

    def test_a_project_switch_mid_run_discards_the_result(self):
        h = BlueprintHarness()
        layer = h.add_layer()

        def switch_then_finish(*args, **kwargs):
            h.session.project = FakeProject()   # the guard let one slip through
            return FakeDrawing(), None

        h.generate = switch_then_finish
        response = h.client.post(
            f"/api/composition/layers/{layer.id}/pathfinding/generate", json={})

        self.assertEqual(response.status_code, 409)
        self.assertIn("Project changed", response.get_json()["error"])
        self.assertEqual(h.session.project.saves, 0,
                         "the old project's layer must not be written into the new one")
        self.assertIsNone(h.session.drawing)


class GenerateBlocksProjectTransitionTest(unittest.TestCase):
    """A generate in flight is a synchronous operation: switching projects under
    it is what corrupted the layer stack, so the guard must see it."""

    def setUp(self):
        from web import server

        self.server = server
        self.client = server.app.test_client()
        self.original_generate = server._generate_pathfinding_for_layer
        self.entered = threading.Event()
        self.release = threading.Event()

    def tearDown(self):
        self.release.set()
        self.server._generate_pathfinding_for_layer = self.original_generate
        with self.server._operations_lock:
            self.server._operations.clear()

    def test_switch_is_refused_while_a_generate_holds_the_project(self):
        server = self.server
        layer = server.SESSION.project.composition.add_layer(
            LAYER_A, "Generating", "pathfinding", {})

        def blocking_generate(layer, data, wide=None, project=None):
            self.entered.set()
            self.release.wait(timeout=5)
            return None, ("cancelled", 400)

        server._generate_pathfinding_for_layer = blocking_generate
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
