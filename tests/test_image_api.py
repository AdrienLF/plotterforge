import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import engine.project as project_mod
import web.server as server


class ImageApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_projects_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)
        self.old_project = server.SESSION.project
        server.SESSION.project = project_mod.create_project("Image API test")
        self.client = server.app.test_client()

    def tearDown(self):
        server.SESSION.project = self.old_project
        project_mod.PROJECTS_DIR = self.old_projects_dir
        self.tmp.cleanup()

    def _png_bytes(self, size=(3, 2)) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", size, "red").save(buf, format="PNG")
        return buf.getvalue()

    def _upload(self):
        return self.client.post(
            "/api/image",
            data={"file": (io.BytesIO(self._png_bytes()), "sample.png")},
            content_type="multipart/form-data",
        )

    def _upload_as_pathfinding(self):
        return self.client.post(
            "/api/image",
            data={
                "file": (io.BytesIO(self._png_bytes()), "sample.png"),
                "layer_kind": "pathfinding",
            },
            content_type="multipart/form-data",
        )

    def test_upload_returns_image_url_not_embedded_data_url(self):
        response = self._upload()

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["width"], 3)
        self.assertEqual(payload["height"], 2)
        self.assertIn("image_url", payload)
        self.assertNotIn("data_url", payload)

        image_response = self.client.get(payload["image_url"])
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.mimetype, "image/png")
        image_response.close()

    def test_upload_creates_a_fitted_raster_layer(self):
        payload = self._upload().get_json()

        layers = payload["composition"]["layers"]
        layer = next(l for l in layers if l["id"] == payload["layer_id"])
        self.assertEqual(layer["kind"], "raster")
        self.assertEqual(layer["name"], "sample")
        self.assertEqual(layer["display_mode"], "raster")
        # Fitted (never cropped) into the drawing area, centred, aspect kept.
        self.assertAlmostEqual(layer["width"] / layer["height"], 3 / 2, places=4)
        ix, iy, iw, ih = server.SESSION.project.area.inner_rect_mm()
        self.assertAlmostEqual(layer["x"], ix + (iw - layer["width"]) / 2, places=3)
        self.assertAlmostEqual(layer["y"], iy + (ih - layer["height"]) / 2, places=3)
        self.assertLessEqual(layer["width"], iw + 1e-6)
        self.assertLessEqual(layer["height"], ih + 1e-6)

        # The layer owns its raster file, served uncropped.
        raster = self.client.get(f"/api/composition/layers/{layer['id']}/raster")
        self.assertEqual(raster.status_code, 200)
        with Image.open(io.BytesIO(raster.data)) as served:
            self.assertEqual(served.size, (3, 2))
        raster.close()

    def test_pathfinding_upload_creates_one_self_owned_layer(self):
        payload = self._upload_as_pathfinding().get_json()

        layers = payload["composition"]["layers"]
        self.assertEqual(len(layers), 1)
        layer = layers[0]
        self.assertEqual(layer["id"], payload["layer_id"])
        self.assertEqual(layer["kind"], "pathfinding")
        self.assertEqual(layer["display_mode"], "pathfinding")
        self.assertEqual(
            layer["source"]["raster_source_layer_id"], layer["id"]
        )
        self.assertIn(layer["id"], layer["image_path"])
        self.assertEqual(
            server.SESSION.project.source_layer_id, layer["id"]
        )
        self.assertTrue(
            (server.SESSION.project.dir / layer["image_path"]).is_file()
        )

    def test_image_upload_rejects_an_unknown_layer_kind_without_mutation(self):
        response = self.client.post(
            "/api/image",
            data={
                "file": (io.BytesIO(self._png_bytes()), "sample.png"),
                "layer_kind": "generator",
            },
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json()["error"], "Unknown image layer kind"
        )
        self.assertEqual(server.SESSION.project.composition.layers, [])

    def test_deleting_a_direct_pathfinding_import_removes_its_raster(self):
        payload = self._upload_as_pathfinding().get_json()
        layer_id = payload["layer_id"]
        image_path = (
            server.SESSION.project.dir
            / payload["composition"]["layers"][0]["image_path"]
        )
        self.assertTrue(image_path.is_file())

        deleted = self.client.delete(
            f"/api/composition/layers/{layer_id}"
        )

        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(
            deleted.get_json()["composition"]["layers"], []
        )
        self.assertIsNone(server.SESSION.project.source_layer_id)
        self.assertFalse(image_path.exists())

    def test_raster_layer_thumbnail_is_a_bounded_png(self):
        response = self.client.post(
            "/api/image",
            data={
                "file": (
                    io.BytesIO(self._png_bytes((240, 120))),
                    "large.png",
                )
            },
            content_type="multipart/form-data",
        )
        layer_id = response.get_json()["layer_id"]

        thumbnail = self.client.get(
            f"/api/composition/layers/{layer_id}/thumbnail"
        )

        self.assertEqual(thumbnail.status_code, 200)
        self.assertEqual(thumbnail.mimetype, "image/png")
        self.assertIn("private", thumbnail.headers["Cache-Control"])
        with Image.open(io.BytesIO(thumbnail.data)) as served:
            self.assertEqual(served.size, (96, 48))
        thumbnail.close()

    def test_exif_orientation_is_baked_in_so_aspect_is_correct(self):
        # A 600x200 JPEG tagged orientation 6 renders as 200x600 in browsers;
        # the layer box and stored pixels must agree with that.
        exif = Image.Exif()
        exif[0x0112] = 6
        buf = io.BytesIO()
        Image.new("RGB", (600, 200), "#888").save(buf, "JPEG", exif=exif)
        buf.seek(0)
        payload = self.client.post(
            "/api/image",
            data={"file": (buf, "phone photo.jpg")},
            content_type="multipart/form-data",
        ).get_json()

        self.assertEqual((payload["width"], payload["height"]), (200, 600))
        layer = next(l for l in payload["composition"]["layers"]
                     if l["id"] == payload["layer_id"])
        self.assertAlmostEqual(layer["width"] / layer["height"], 200 / 600, places=4)

        raster = self.client.get(f"/api/composition/layers/{layer['id']}/raster")
        with Image.open(io.BytesIO(raster.data)) as served:
            self.assertEqual(served.size, (200, 600))
            self.assertEqual(int(served.getexif().get(0x0112, 1) or 1), 1)
        raster.close()

    def test_raster_layer_accepts_rotation_patch(self):
        payload = self._upload().get_json()
        layer_id = payload["layer_id"]

        response = self.client.patch(
            f"/api/composition/layers/{layer_id}",
            json={"rotation": 405.0},
        )
        self.assertEqual(response.status_code, 200)
        layer = next(l for l in response.get_json()["composition"]["layers"]
                     if l["id"] == layer_id)
        self.assertAlmostEqual(layer["rotation"], 45.0)

    def test_retained_source_is_never_served_as_an_unowned_layer_raster(self):
        payload = self._upload().get_json()
        composition = server.SESSION.project.composition
        self.assertTrue(composition.delete_layer(payload["layer_id"]))
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" '
            'height="10mm"><circle cx="5" cy="5" r="4"/></svg>'
        )

        for kind, source in (
            ("generate", {"generator_id": "spokes_and_circles"}),
            ("svg", {}),
            ("svg", {"bridge": "cavalry"}),
        ):
            with self.subTest(kind=kind, source=source):
                layer = composition.add_layer(svg, kind, kind, source)
                response = self.client.get(
                    f"/api/composition/layers/{layer.id}/raster"
                )
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.get_json()["error"], "Layer has no raster source"
                )

        pathfinding = composition.add_layer(
            svg, "Pathfinding", "pathfinding", {}
        )
        response = self.client.get(
            f"/api/composition/layers/{pathfinding.id}/raster"
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.get_json()["error"], "Layer has no raster source"
        )
        thumbnail = self.client.get(
            f"/api/composition/layers/{pathfinding.id}/thumbnail"
        )
        self.assertEqual(thumbnail.status_code, 404)
        self.assertEqual(
            thumbnail.get_json()["error"], "Layer has no raster source"
        )

        broken_raster = composition.add_raster_layer(
            "Missing raster", 10, 10, {}
        )
        response = self.client.get(
            f"/api/composition/layers/{broken_raster.id}/raster"
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.get_json()["error"], "Layer has no raster source"
        )


if __name__ == "__main__":
    unittest.main()
