"""The segmentation blueprint's HTTP contract, built without web.server.

Behavioural coverage of the real pipeline — SAM2 prediction, region persistence,
EXIF-corrected upload — lives in test_regions and test_image_api, which drive the
whole application. What is here instead is the request/response half: the 404 and
400 shapes this route family shares, and the fact that the blueprint needs a
session, settings and two callbacks rather than the Flask module.
"""

import base64
import io
import unittest

from flask import Flask, g

from engine.composition import Composition
from web.routes.segmentation import (
    SegmentationRouteDeps,
    create_segmentation_routes,
)

from PIL import Image


def _data_url(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class FakeRegion:
    def __init__(self, region_id="r1", name="Head"):
        self.id = region_id
        self.name = name
        self.mask_path = f"regions/{region_id}.png"

    def to_dict(self):
        return {"id": self.id, "name": self.name}


class FakeProject:
    def __init__(self, tmp_path):
        self.id = "seg-test"
        self.dir = tmp_path
        self.image_name = ""
        self.image_path = None
        self.composition = Composition()
        self.regions = []
        self.selected_region_id = None
        self.field_masks = []
        self.saves = 0

    def save(self):
        self.saves += 1

    # regions
    def get_region(self, region_id):
        return next((r for r in self.regions if r.id == region_id), None)

    def add_region(self, name, mask, positive_points, negative_points, bbox_px):
        region = FakeRegion(f"r{len(self.regions) + 1}", name)
        region.added = {"mask": mask, "positive_points": positive_points,
                        "negative_points": negative_points, "bbox_px": bbox_px}
        self.regions.append(region)
        return region

    def update_region(self, region_id, **changes):
        region = self.get_region(region_id)
        if region is None:
            return None
        region.changes = changes
        if "name" in changes:
            region.name = changes["name"]
        return region

    def delete_region(self, region_id):
        region = self.get_region(region_id)
        if region is None:
            return False
        self.regions.remove(region)
        return True

    # field masks
    def get_field_mask(self, fid):
        return next((m for m in self.field_masks if m["id"] == fid), None)

    def add_field_mask(self, name, image):
        mask = {"id": f"f{len(self.field_masks) + 1}", "name": name,
                "path": "fields/f.png", "image": image}
        self.field_masks.append(mask)
        return mask

    def delete_field_mask(self, fid):
        mask = self.get_field_mask(fid)
        if mask is None:
            return False
        self.field_masks.remove(mask)
        return True

    def open_image(self):
        return None


class FakeAdapter:
    def __init__(self, model=None):
        self.model = model or "sam2.1_hiera_tiny"
        self.builds = 1
        self.predict_error = None

    def status(self):
        return {"available": True, "model": self.model}

    def set_model(self, model):
        if model not in ("sam2.1_hiera_tiny", "sam2.1_hiera_large"):
            raise ValueError(f"Unknown model: {model!r}")
        self.model = model

    def predict(self, image, positive, negative):
        if self.predict_error:
            raise self.predict_error
        return Image.new("L", (4, 4), 255)


class FakeSession:
    def __init__(self, tmp_path):
        self.project = FakeProject(tmp_path)
        self.segmentation_adapter = None
        self.field_preview_cache = {}


class SegmentationHarness:
    def __init__(self, tmp_path):
        self.session = FakeSession(tmp_path)
        self.settings = {"sam_model": "sam2.1_hiera_tiny"}
        self.saved_settings = []
        self.dirty = False

        deps = SegmentationRouteDeps(
            session=self.session,
            settings=self.settings,
            save_settings=self.saved_settings.append,
            composition_payload=lambda project=None: (
                project or self.session.project
            ).composition.to_dict(include_svg=True),
            mark_composition_dirty=self._mark_dirty,
        )
        app = Flask(__name__)
        app.before_request(lambda: setattr(g, "request_id", "req_test"))
        app.register_blueprint(create_segmentation_routes(deps))
        self.client = app.test_client()

    def _mark_dirty(self):
        self.dirty = True

    def install_adapter(self):
        self.session.segmentation_adapter = FakeAdapter()
        return self.session.segmentation_adapter


class SegmentationRouteTestCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.h = SegmentationHarness(Path(self.tmp.name))


class UnknownIdTest(SegmentationRouteTestCase):
    """Region and field-mask ids outlive the things they name.

    The SPA holds them across project switches and deletes, so a stale id is a
    routine client state and must be a 404, not a 500.
    """

    def test_region_routes_404_on_a_missing_id(self):
        cases = [
            ("PATCH", "/api/regions/ghost", {"json": {"name": "x"}}),
            ("DELETE", "/api/regions/ghost", {}),
            ("GET", "/api/regions/ghost/mask", {}),
        ]
        for method, path, kwargs in cases:
            with self.subTest(method=method, path=path):
                response = self.h.client.open(path, method=method, **kwargs)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.get_json()["error"], "Unknown region")

    def test_field_mask_routes_404_on_a_missing_id(self):
        cases = [
            ("GET", "/api/fields/ghost.png", {}),
            ("PATCH", "/api/fields/ghost", {"json": {"name": "x"}}),
            ("DELETE", "/api/fields/ghost", {}),
        ]
        for method, path, kwargs in cases:
            with self.subTest(method=method, path=path):
                response = self.h.client.open(path, method=method, **kwargs)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.get_json()["error"], "Unknown field mask")

    def test_a_region_whose_mask_file_vanished_is_reported_separately(self):
        """A missing file is a different failure from a missing region — the
        region row still exists, so the client should not drop it from the list."""
        self.h.session.project.regions.append(FakeRegion())

        response = self.h.client.get("/api/regions/r1/mask")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "Region mask missing")

    def test_source_image_404s_before_one_is_loaded(self):
        response = self.h.client.get("/api/source-image")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"], "No image loaded")


class MaskPayloadValidationTest(SegmentationRouteTestCase):
    def test_a_malformed_mask_is_a_400_not_a_crash(self):
        for payload in ({}, {"mask_png": None}, {"mask_png": "not-base64!!"}):
            with self.subTest(payload=payload):
                response = self.h.client.post("/api/regions", json=payload)

                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.get_json()["error"].startswith("Invalid mask"))
                self.assertEqual(self.h.session.project.regions, [])

    def test_a_malformed_field_mask_image_is_a_400(self):
        response = self.h.client.post("/api/fields", json={"image": "nope"})

        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.get_json()["error"].startswith("Invalid image"))

    def test_creating_a_region_defaults_its_name_and_derives_a_bbox(self):
        mask = Image.new("L", (8, 8), 0)
        mask.paste(255, (2, 2, 6, 6))

        response = self.h.client.post("/api/regions", json={"mask_png": _data_url(mask)})

        self.assertEqual(response.status_code, 200)
        region, = self.h.session.project.regions
        self.assertEqual(region.name, "Region")
        self.assertEqual(region.added["bbox_px"],
                         {"x": 2, "y": 2, "width": 4, "height": 4})
        self.assertEqual(response.get_json()["regions"], [region.to_dict()])

    def test_invert_flips_the_mask_before_it_is_stored(self):
        mask = Image.new("L", (4, 4), 0)
        mask.paste(255, (0, 0, 2, 4))

        self.h.client.post("/api/regions",
                           json={"mask_png": _data_url(mask), "invert": True})

        region, = self.h.session.project.regions
        stored = region.added["mask"]
        self.assertEqual(stored.getpixel((0, 0)), 0)
        self.assertEqual(stored.getpixel((3, 0)), 255)

    def test_patch_only_forwards_the_keys_that_were_sent(self):
        """A partial edit must not blank the fields it did not mention."""
        self.h.session.project.regions.append(FakeRegion())

        response = self.h.client.patch("/api/regions/r1", json={"name": "Torso"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.h.session.project.get_region("r1").changes,
                         {"name": "Torso"})


class SegmentationAdapterTest(SegmentationRouteTestCase):
    def test_the_adapter_is_built_once_and_reused(self):
        """Loading a checkpoint is slow; a per-request adapter would reload it."""
        first = self.h.client.get("/api/segmentation/status")
        adapter = self.h.session.segmentation_adapter
        self.h.client.get("/api/segmentation/status")

        self.assertEqual(first.status_code, 200)
        self.assertIsNotNone(adapter)
        self.assertIs(self.h.session.segmentation_adapter, adapter)

    def test_choosing_a_model_persists_it_to_settings(self):
        self.h.install_adapter()

        response = self.h.client.post("/api/segmentation/model",
                                      json={"model": "sam2.1_hiera_large"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.h.settings["sam_model"], "sam2.1_hiera_large")
        self.assertEqual(self.h.saved_settings, [self.h.settings])

    def test_an_unknown_model_is_rejected_without_touching_settings(self):
        self.h.install_adapter()

        response = self.h.client.post("/api/segmentation/model",
                                      json={"model": "sam2.1_hiera_enormous"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.h.settings["sam_model"], "sam2.1_hiera_tiny")
        self.assertEqual(self.h.saved_settings, [])

    def test_predict_requires_an_image_and_a_positive_point(self):
        self.h.install_adapter()

        no_image = self.h.client.post("/api/segmentation/predict",
                                      json={"positive_points": [{"x": 1, "y": 2}]})
        self.assertEqual(no_image.status_code, 400)
        self.assertEqual(no_image.get_json()["error"], "No image loaded")

        self.h.session.project.open_image = lambda: Image.new("RGB", (8, 8))
        no_points = self.h.client.post("/api/segmentation/predict", json={})
        self.assertEqual(no_points.status_code, 400)
        self.assertEqual(no_points.get_json()["error"],
                         "At least one positive point is required")

    def test_a_prediction_failure_is_a_503_carrying_the_adapter_status(self):
        """The model may be missing or still downloading. The client shows the
        setup state, so the error alone is not enough."""
        adapter = self.h.install_adapter()
        adapter.predict_error = RuntimeError("checkpoint not downloaded")
        self.h.session.project.open_image = lambda: Image.new("RGB", (8, 8))

        response = self.h.client.post(
            "/api/segmentation/predict",
            json={"positive_points": [{"x": 1, "y": 2}]})

        self.assertEqual(response.status_code, 503)
        payload = response.get_json()
        self.assertEqual(payload["error"], "checkpoint not downloaded")
        self.assertEqual(payload["status"], adapter.status())

    def test_prompt_points_are_cleaned_of_unusable_entries(self):
        adapter = self.h.install_adapter()
        self.h.session.project.open_image = lambda: Image.new("RGB", (8, 8))

        response = self.h.client.post("/api/segmentation/predict", json={
            # Dropped: a missing coordinate, a non-numeric one, a null entry.
            # Kept and coerced: a numeric string, which is what a DOM input gives.
            "positive_points": [{"x": 1, "y": 2}, {"x": "no", "y": 1}, None, {"y": 4}],
            "negative_points": [{"x": 3, "y": "4"}],
        })

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["positive_points"], [{"x": 1.0, "y": 2.0}])
        self.assertEqual(payload["negative_points"], [{"x": 3.0, "y": 4.0}])
        self.assertTrue(payload["mask_png"].startswith("data:image/png;base64,"))


class FieldMaskTest(SegmentationRouteTestCase):
    def test_listing_exposes_only_id_and_name(self):
        """The on-disk path is server-side detail; the client fetches by id."""
        self.h.client.post("/api/fields",
                           json={"image": _data_url(Image.new("L", (4, 4))),
                                 "name": "Density"})

        response = self.h.client.get("/api/fields")

        self.assertEqual(response.get_json()["field_masks"],
                         [{"id": "f1", "name": "Density"}])

    def test_a_blank_rename_is_ignored_rather_than_clearing_the_name(self):
        self.h.client.post("/api/fields",
                           json={"image": _data_url(Image.new("L", (4, 4))),
                                 "name": "Density"})
        self.h.session.project.saves = 0

        response = self.h.client.patch("/api/fields/f1", json={"name": "   "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["field_mask"]["name"], "Density")
        self.assertEqual(self.h.session.project.saves, 0,
                         "a no-op rename must not rewrite the manifest")

    def test_delete_removes_the_mask(self):
        self.h.client.post("/api/fields",
                           json={"image": _data_url(Image.new("L", (4, 4)))})

        response = self.h.client.delete("/api/fields/f1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.h.session.project.field_masks, [])


if __name__ == "__main__":
    unittest.main()
