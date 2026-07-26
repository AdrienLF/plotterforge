"""The path-finding operation, driven without Flask.

This file deliberately never imports web.server or builds a test client. A
generate is the app's longest-running piece of work and the one most exposed to
a project switch landing mid-flight; being able to run it against a fake session
is what makes those outcomes testable at all, rather than inferred from an HTTP
status code.
"""

import shutil
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from engine.canvas import DrawingArea
from engine.composition import Composition
from engine.pens import DrawingSet
from engine.pfm import REGISTRY
from engine.pfm.base import PFM
from web.services import pathfinding

LAYER_A = """<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">
  <path d="M0 0 L10 0"/>
</svg>"""

TEST_PFM_ID = "_service_test_pfm"


class FakeRegion:
    def __init__(self, region_id="r1", name="Head"):
        self.id = region_id
        self.name = name
        self.source_layer_id = ""
        self.bbox_px = {"x": 0, "y": 0, "width": 4, "height": 4}


class FakeProject:
    """Just enough Project for a generate: images, settings, and a save counter."""

    def __init__(self, root, project_id="p1", with_image=True):
        self.id = project_id
        self.dir = root
        self.pfm_id = TEST_PFM_ID
        self.composition = Composition()
        self.area = DrawingArea()
        self.drawing_set = DrawingSet()
        self.regions = {}
        self.saves = 0
        self.with_image = with_image
        (root / "layers").mkdir(exist_ok=True)

    def attach_layer_image(self, layer):
        if not self.with_image:
            return
        layer.image_path = f"layers/{layer.id}.png"
        Image.new("RGB", (8, 8), "white").save(
            self.dir / layer.image_path)

    def save_composition_layers(self):
        self.saves += 1

    def get_region(self, region_id):
        return self.regions.get(region_id)

    def open_region_mask(self, region_id):
        return None

    def open_layer_image(self, layer):
        path = self.dir / layer.image_path if layer.image_path else None
        if path is None or not path.exists():
            return None
        return Image.open(path).convert("RGB")

    def open_layer_region_image(self, layer, region_id):
        return self.open_layer_image(layer)

    def open_field_mask(self, fid):
        return None


class FakeSession:
    """The parts of web.session.Session a run touches, with the same semantics.

    The real registry's own behaviour (locking, release on failure, what the
    transition guard sees) is covered in test_operation_guard.py; here it only
    has to capture a project and answer whether it is still the open one.
    """

    def __init__(self, project):
        self.project = project
        self.composition_dirty = False
        self.operations = []   # labels registered, in order

    @contextmanager
    def operation(self, label):
        self.operations.append(label)
        yield self.project

    def project_changed(self, project):
        return project is not self.project

    def save_layers_if_current(self, project):
        if self.project_changed(project):
            return False
        project.save_composition_layers()
        return True


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        # A trivial registered PFM: this suite is about the orchestration around
        # a run, not about any particular sampler.
        self.pfm_runs = []
        REGISTRY[TEST_PFM_ID] = PFM(
            id=TEST_PFM_ID, name="Service test", family="grid", style="(grid)",
            params=[], generate=self._generate,
        )
        self.addCleanup(REGISTRY.pop, TEST_PFM_ID, None)

        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.project = FakeProject(self.root)
        self.session = FakeSession(self.project)
        self.undo_labels = []
        self.applied_area = []
        self.applied_drawing_set = []
        self.progress = []
        self.deps = pathfinding.PathfindingDeps(
            push_undo=self.undo_labels.append,
            apply_area=lambda data, project=None: self.applied_area.append(data),
            apply_drawing_set=(
                lambda data, project=None: self.applied_drawing_set.append(data)),
            report_progress=lambda stage, frac: self.progress.append((stage, frac)),
        )

    def _generate(self, work, vals, seed, size):
        self.pfm_runs.append(vals)
        return []

    def add_layer(self, name="Layer", svg=LAYER_A, kind="pathfinding"):
        layer = self.project.composition.add_layer(svg, name, kind, {})
        self.project.attach_layer_image(layer)
        return layer

    def run_generate(self, layer_id, data=None):
        return pathfinding.generate_layer_pathfinding(
            self.session, layer_id, data or {}, self.deps)


class SuccessfulRunTest(ServiceTestCase):
    def test_stamps_the_layer_and_persists_once(self):
        layer = self.add_layer()
        self.project.saves = 0

        result = self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertIs(result.layer, layer)
        self.assertIs(result.project, self.project)
        self.assertEqual(layer.kind, "pathfinding")
        self.assertEqual(layer.pathfinding_style["status"], "clean")
        self.assertEqual(layer.pathfinding_style["pfm_id"], TEST_PFM_ID)
        self.assertEqual(layer.source["pfm_id"], TEST_PFM_ID)
        self.assertEqual(self.project.saves, 1)
        self.assertIsNotNone(result.drawing)
        self.assertTrue(self.session.composition_dirty)

    def test_standalone_pathfinding_output_is_always_paths_only(self):
        layer = self.add_layer()
        owned_image = layer.image_path
        layer.display_mode = "both"

        self.run_generate(
            layer.id,
            {"pfm_id": TEST_PFM_ID, "display_mode": "raster"},
        )

        self.assertEqual(layer.kind, "pathfinding")
        self.assertEqual(layer.display_mode, "pathfinding")
        self.assertEqual(layer.image_path, owned_image)

    def test_the_run_registers_with_the_session(self):
        # Unregistered, a generate is invisible to the project-transition guard
        # and a switch mid-run becomes a race instead of a 409.
        layer = self.add_layer()

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertEqual(self.session.operations, ["path finding"])

    def test_records_provenance_and_an_occlusion_footprint(self):
        layer = self.add_layer()

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertEqual(layer.occlusion_mask["type"], "rect")
        self.assertEqual(layer.occlusion_mask["width"], round(layer.width, 4))
        self.assertEqual(layer.pathfinding_style["cache"]["draft"], False)
        self.assertIn("area", layer.source)

    def test_a_draft_stays_stale_so_apply_is_still_offered(self):
        layer = self.add_layer()

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID, "draft": True})

        self.assertEqual(layer.pathfinding_style["status"], "stale")
        self.assertTrue(layer.pathfinding_style["cache"]["draft"])

    def test_overwriting_artwork_snapshots_undo_but_a_draft_does_not(self):
        layer = self.add_layer()

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})
        self.assertEqual(self.undo_labels, ["regenerate “Layer”"])

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID, "draft": True})
        self.assertEqual(self.undo_labels, ["regenerate “Layer”"],
                         "a draft preview must not flood the undo stack")

    def test_request_overrides_reach_the_project_before_the_run(self):
        layer = self.add_layer()
        area = {"width": 100.0}
        pens = {"pens": []}

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID, "area": area,
                                     "drawing_set": pens})

        self.assertEqual(self.applied_area, [area])
        self.assertEqual(self.applied_drawing_set, [pens])

    def test_progress_is_reported_while_the_run_is_still_blocking(self):
        """The request stays open for the whole run, so these events are the only
        thing the browser hears until it returns."""
        layer = self.add_layer()

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        stages = [stage for stage, _ in self.progress]
        self.assertIn("sampling", stages)
        self.assertEqual(stages[-1], "done")
        fractions = [frac for _, frac in self.progress]
        self.assertEqual(fractions, sorted(fractions), "progress must not go backwards")
        self.assertEqual(fractions[-1], 1.0)

    def test_progress_reporting_is_optional(self):
        """A caller that does not want progress must not have to pass a no-op."""
        self.deps = pathfinding.PathfindingDeps(
            push_undo=self.undo_labels.append,
            apply_area=lambda data, project=None: None,
            apply_drawing_set=lambda data, project=None: None,
        )
        layer = self.add_layer()

        result = self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertIsNotNone(result.drawing)
        self.assertEqual(self.progress, [])

    def test_an_explicit_null_region_means_the_whole_image(self):
        layer = self.add_layer()
        self.project.regions["r1"] = FakeRegion()
        layer.region_id = "r1"

        self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID, "region_id": None})

        self.assertIsNone(layer.region_id,
                          "switching back to the whole image must take effect")


class FailureTest(ServiceTestCase):
    def test_unknown_layer(self):
        with self.assertRaises(pathfinding.UnknownLayer):
            self.run_generate("nope")
        self.assertEqual(self.project.saves, 0)

    def test_missing_source_image(self):
        layer = self.add_layer()
        layer.image_path = ""
        self.project.saves = 0

        with self.assertRaises(pathfinding.NoSourceImage) as caught:
            self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertEqual(str(caught.exception), "Layer has no raster source")
        self.assertIs(caught.exception.project, self.project)
        self.assertEqual(layer.pathfinding_style["status"], "error")
        self.assertEqual(self.project.saves, 1,
                         "the error is persisted so the badge survives a reload")

    def test_unknown_pfm_keeps_the_existing_artwork(self):
        layer = self.add_layer()
        original_svg = layer.svg

        with self.assertRaises(pathfinding.UnknownPfm):
            self.run_generate(layer.id, {"pfm_id": "not_installed"})

        self.assertEqual(layer.svg, original_svg,
                         "a missing PFM must not destroy cached artwork")
        self.assertEqual(layer.pathfinding_style["error"], "Unknown PFM")

    def test_unknown_region(self):
        layer = self.add_layer()

        with self.assertRaises(pathfinding.UnknownRegion) as caught:
            self.run_generate(layer.id,
                              {"pfm_id": TEST_PFM_ID, "region_id": "ghost"})

        self.assertIn("ghost", str(caught.exception))

    def test_unopenable_image(self):
        layer = self.add_layer()
        self.project.open_layer_image = lambda target: None

        with self.assertRaises(pathfinding.SourceImageUnavailable):
            self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

    def test_a_pfm_crash_never_reports_a_blank_message(self):
        def boom(*args):
            raise ValueError()   # stringifies to ""

        REGISTRY[TEST_PFM_ID].generate = boom
        layer = self.add_layer()

        with self.assertRaises(pathfinding.GenerationFailed) as caught:
            self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertEqual(str(caught.exception), "ValueError during path finding")
        self.assertEqual(layer.pathfinding_style["error"],
                         "ValueError during path finding")


class ProjectSwitchTest(ServiceTestCase):
    """The reason this operation was pulled out of the request handler."""

    def test_a_switch_mid_run_discards_the_result(self):
        layer = self.add_layer()
        elsewhere = FakeProject(self.root, project_id="p2")
        original = REGISTRY[TEST_PFM_ID].generate

        def switch_then_generate(*args):
            self.session.project = elsewhere   # the guard let one slip through
            return original(*args)

        REGISTRY[TEST_PFM_ID].generate = switch_then_generate
        self.project.saves = 0

        with self.assertRaises(pathfinding.ProjectChanged) as caught:
            self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertIs(caught.exception.project, self.project,
                      "the error reports the project the run was bound to")
        self.assertEqual(self.project.saves, 0)
        self.assertEqual(elsewhere.saves, 0,
                         "the old project's layer must not be written into the new one")
        self.assertFalse(self.session.composition_dirty)

    def test_a_failure_after_a_switch_writes_nothing(self):
        layer = self.add_layer()
        elsewhere = FakeProject(self.root, project_id="p2")

        def switch_then_fail(*args):
            self.session.project = elsewhere
            raise RuntimeError("pfm blew up")

        REGISTRY[TEST_PFM_ID].generate = switch_then_fail
        self.project.saves = 0

        with self.assertRaises(pathfinding.GenerationFailed):
            self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertEqual(layer.pathfinding_style["status"], "error",
                         "the layer still remembers why, in memory")
        self.assertEqual(self.project.saves, 0)
        self.assertEqual(elsewhere.saves, 0)

    def test_the_run_reads_settings_from_the_captured_project_only(self):
        layer = self.add_layer()
        captured_area = self.project.area
        elsewhere = FakeProject(self.root, project_id="p2")
        elsewhere.area = DrawingArea(width=1.0, height=1.0)
        original = REGISTRY[TEST_PFM_ID].generate

        def switch_then_generate(work, vals, seed, size):
            self.session.project = elsewhere
            return original(work, vals, seed, size)

        REGISTRY[TEST_PFM_ID].generate = switch_then_generate

        with self.assertRaises(pathfinding.ProjectChanged):
            self.run_generate(layer.id, {"pfm_id": TEST_PFM_ID})

        self.assertIs(self.project.area, captured_area,
                      "settings came from the captured project, not the new one")


if __name__ == "__main__":
    unittest.main()
