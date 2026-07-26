"""Raster ownership regressions across import, deletion, cloning and restore.

The invariant is intentionally stronger than "the canvas looks blank":
pathfinding may only read the raster file named by its own layer, while vector,
generator and Cavalry layers may not retain an image path at all.
"""

import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from engine import project as project_mod
import web.server as server


BLANK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" '
    'viewBox="0 0 10 10"></svg>'
)


class RasterOwnershipApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_projects_dir = project_mod.PROJECTS_DIR
        self.old_project = server.SESSION.project
        self.old_current_svg = server.SESSION.current_svg
        self.old_dirty = server.SESSION.composition_dirty
        project_mod.PROJECTS_DIR = Path(self.tmp.name)
        server.SESSION.project = project_mod.create_project("Raster ownership")
        server.SESSION.current_svg = None
        server.SESSION.composition_dirty = True
        server.SESSION.undo_stacks.clear()
        server.SESSION.field_preview_cache.clear()
        self.client = server.app.test_client()

    def tearDown(self):
        server.SESSION.project = self.old_project
        server.SESSION.current_svg = self.old_current_svg
        server.SESSION.composition_dirty = self.old_dirty
        server.SESSION.undo_stacks.clear()
        server.SESSION.field_preview_cache.clear()
        project_mod.PROJECTS_DIR = self.old_projects_dir
        self.tmp.cleanup()

    @staticmethod
    def _png_bytes(colour="#804020", size=(12, 8)):
        buf = io.BytesIO()
        Image.new("RGB", size, colour).save(buf, "PNG")
        return buf.getvalue()

    def _upload(self):
        response = self.client.post(
            "/api/image",
            data={
                "file": (
                    io.BytesIO(self._png_bytes()),
                    "source.png",
                )
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def _layer(self, layer_id):
        return next(
            layer for layer in server.SESSION.project.composition.layers
            if layer.id == layer_id
        )

    def test_exact_delete_then_new_pathfinding_repro_has_no_input(self):
        upload = self._upload()
        project = server.SESSION.project
        raster = self._layer(upload["layer_id"])
        raster_path = project.dir / raster.image_path
        self.assertTrue(raster_path.is_file())

        deleted = self.client.delete(
            f"/api/composition/layers/{raster.id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(raster_path.exists())
        self.assertIsNone(project.source_layer_id)
        self.assertIsNone(project.image_path)
        self.assertEqual(self.client.get("/api/source-image").status_code, 404)

        added = self.client.post("/api/composition/add-layer", json={})
        self.assertEqual(added.status_code, 400)
        self.assertEqual(
            added.get_json()["error"],
            "Path-finding layer requires a raster source",
        )
        self.assertEqual(project.composition.layers, [])

        reloaded = project_mod.Project.load(project.id)
        self.assertEqual(reloaded.composition.layers, [])
        self.assertIsNone(reloaded.image_path)

    def test_import_writes_one_layer_owned_raster_and_no_global_copy(self):
        upload = self._upload()
        project = server.SESSION.project
        layer = self._layer(upload["layer_id"])

        self.assertEqual(layer.image_path, f"layers/{layer.id}.png")
        self.assertEqual(
            (project.dir / layer.image_path).read_bytes(),
            self._png_bytes(),
        )
        self.assertEqual(list(project.dir.glob("source.*")), [])
        manifest = json.loads((project.dir / "project.json").read_text())
        self.assertEqual(manifest["source_layer_id"], layer.id)
        self.assertEqual(
            manifest["composition"]["layers"][0]["image_path"],
            layer.image_path,
        )

    def test_new_pathfinding_copies_selected_raster_into_unique_owned_file(self):
        upload = self._upload()
        project = server.SESSION.project
        source = self._layer(upload["layer_id"])
        added = self.client.post(
            "/api/composition/add-layer",
            json={"source_layer_id": source.id},
        )
        self.assertEqual(added.status_code, 200)
        path_layer = self._layer(
            added.get_json()["composition"]["layers"][-1]["id"])

        self.assertNotEqual(path_layer.image_path, source.image_path)
        self.assertEqual(
            (project.dir / path_layer.image_path).read_bytes(),
            (project.dir / source.image_path).read_bytes(),
        )
        self.assertEqual(
            path_layer.source["raster_source_layer_id"], source.id)

        source_path = project.dir / source.image_path
        path_path = project.dir / path_layer.image_path
        deleted = self.client.delete(
            f"/api/composition/layers/{source.id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(source_path.exists())
        self.assertTrue(path_path.exists())
        self.assertNotIn("raster_source_layer_id", path_layer.source)
        self.assertEqual(
            self.client.get(
                f"/api/composition/layers/{path_layer.id}/raster"
            ).status_code,
            200,
        )

    def test_explicit_source_wins_when_multiple_rasters_exist(self):
        first_upload = self._upload()
        first = self._layer(first_upload["layer_id"])
        second_upload = self._upload()
        second = self._layer(second_upload["layer_id"])
        self.assertEqual(
            server.SESSION.project.source_layer_id,
            second.id,
            "the second import is active, so this catches hidden fallback use",
        )

        added = self.client.post(
            "/api/composition/add-layer",
            json={"source_layer_id": first.id},
        )

        self.assertEqual(added.status_code, 200)
        path_layer = self._layer(
            added.get_json()["composition"]["selected_layer_id"])
        self.assertEqual(
            path_layer.source["raster_source_layer_id"],
            first.id,
        )
        self.assertNotEqual(
            path_layer.source["raster_source_layer_id"],
            second.id,
        )

    def test_unavailable_source_file_cannot_create_a_blank_pathfinding_layer(self):
        upload = self._upload()
        project = server.SESSION.project
        source = self._layer(upload["layer_id"])
        (project.dir / source.image_path).unlink()
        before_ids = [
            layer.id for layer in project.composition.layers
        ]
        previous_selected_id = project.composition.selected_layer_id

        added = self.client.post(
            "/api/composition/add-layer",
            json={"source_layer_id": source.id},
        )

        self.assertEqual(added.status_code, 404)
        self.assertEqual(
            added.get_json()["error"],
            "Raster source is unavailable",
        )
        self.assertEqual(
            [layer.id for layer in project.composition.layers],
            before_ids,
        )
        self.assertEqual(
            project.composition.selected_layer_id,
            previous_selected_id,
        )

    def test_duplicate_owns_a_distinct_file_and_survives_original_delete(self):
        upload = self._upload()
        project = server.SESSION.project
        original = self._layer(upload["layer_id"])
        duplicated = self.client.post(
            f"/api/composition/layers/{original.id}/duplicate")
        self.assertEqual(duplicated.status_code, 200)
        copy_id = duplicated.get_json()["composition"]["selected_layer_id"]
        copied = self._layer(copy_id)

        self.assertNotEqual(copied.image_path, original.image_path)
        self.assertEqual(
            (project.dir / copied.image_path).read_bytes(),
            (project.dir / original.image_path).read_bytes(),
        )
        self.client.delete(f"/api/composition/layers/{original.id}")
        self.assertTrue((project.dir / copied.image_path).exists())
        self.assertEqual(
            self.client.get(
                f"/api/composition/layers/{copied.id}/raster"
            ).status_code,
            200,
        )

    def test_source_delete_removes_derivatives_and_every_reference(self):
        upload = self._upload()
        project = server.SESSION.project
        source = self._layer(upload["layer_id"])
        region = project.add_region(
            "Area",
            Image.new("L", (12, 8), 255),
            bbox_px={"x": 0, "y": 0, "width": 12, "height": 8},
        )
        field = project.add_field_mask(
            "Density", Image.new("L", (12, 8), 128))
        added = self.client.post(
            "/api/composition/add-layer",
            json={"source_layer_id": source.id, "region_id": region.id},
        )
        target = self._layer(
            added.get_json()["composition"]["layers"][-1]["id"])
        binding = {
            "field_bindings": {
                "spacing": {
                    "kind": "scalar",
                    "layers": [{"type": "paint", "paint_id": field["id"]}],
                }
            }
        }
        target.source["region_id"] = region.id
        target.source["region_name"] = region.name
        target.source["params"] = binding
        target.pathfinding_style = {"params": binding}
        project.params = binding
        project.save_composition_layers()
        region_path = project.dir / region.mask_path
        field_path = project.dir / field["path"]

        response = self.client.delete(
            f"/api/composition/layers/{source.id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(project.regions, [])
        self.assertEqual(project.field_masks, [])
        self.assertFalse(region_path.exists())
        self.assertFalse(field_path.exists())
        self.assertIsNone(target.region_id)
        self.assertIsNone(target.occlusion_mask)
        self.assertNotIn("region_id", target.source)
        self.assertNotIn("region_name", target.source)
        self.assertNotIn("raster_source_layer_id", target.source)
        self.assertNotIn("field_bindings", target.source["params"])
        self.assertNotIn(
            "field_bindings", target.pathfinding_style["params"])
        self.assertNotIn("field_bindings", project.params)

    def test_deleting_region_or_field_scrubs_layer_bindings_immediately(self):
        upload = self._upload()
        project = server.SESSION.project
        source = self._layer(upload["layer_id"])
        region = project.add_region(
            "Area", Image.new("L", (12, 8), 255))
        field = project.add_field_mask(
            "Density", Image.new("L", (12, 8), 128))
        added = self.client.post(
            "/api/composition/add-layer",
            json={"source_layer_id": source.id, "region_id": region.id},
        )
        target = self._layer(
            added.get_json()["composition"]["layers"][-1]["id"])
        target.source.update(
            region_id=region.id,
            region_name=region.name,
            params={
                "field_bindings": {
                    "spacing": {
                        "layers": [
                            {"type": "paint", "paint_id": field["id"]}
                        ]
                    }
                }
            },
        )
        target.pathfinding_style = {
            "params": target.source["params"],
            "cache": {"region_id": region.id},
        }
        project.save_composition_layers()

        self.assertEqual(
            self.client.delete(f"/api/regions/{region.id}").status_code,
            200,
        )
        self.assertIsNone(target.region_id)
        self.assertNotIn("region_id", target.source)
        self.assertNotIn("region_id", target.pathfinding_style["cache"])

        self.assertEqual(
            self.client.delete(f"/api/fields/{field['id']}").status_code,
            200,
        )
        self.assertNotIn("field_bindings", target.source["params"])
        self.assertNotIn(
            "field_bindings", target.pathfinding_style["params"])

    def test_svg_replacement_drops_owned_raster_and_active_source(self):
        upload = self._upload()
        project = server.SESSION.project
        raster = self._layer(upload["layer_id"])
        raster_path = project.dir / raster.image_path
        response = self.client.post(
            "/api/upload",
            data={
                "file": (
                    io.BytesIO(BLANK_SVG.encode()),
                    "replacement.svg",
                )
            },
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(raster.kind, "svg")
        self.assertEqual(raster.image_path, "")
        self.assertFalse(raster_path.exists())
        self.assertIsNone(project.source_layer_id)
        self.assertEqual(self.client.get("/api/source-image").status_code, 404)
        self.assertIsNone(response.get_json()["image_url"])

    def test_undo_and_version_restore_the_owned_raster_bytes(self):
        upload = self._upload()
        project = server.SESSION.project
        raster = self._layer(upload["layer_id"])
        original = (project.dir / raster.image_path).read_bytes()

        self.client.delete(f"/api/composition/layers/{raster.id}")
        undo = self.client.post("/api/composition/undo")
        self.assertEqual(undo.status_code, 200)
        restored = self._layer(raster.id)
        self.assertEqual(
            (project.dir / restored.image_path).read_bytes(), original)
        self.assertEqual(project.source_layer_id, raster.id)
        self.assertEqual(self.client.get("/api/source-image").status_code, 200)

        version = project.add_version(
            Image.new("RGB", (8, 8), "white"), name="Raster snapshot")
        project.delete_composition_layer(restored.id)
        project.save_composition_layers()
        self.assertTrue(project.load_version(version.id))
        restored_again = self._layer(raster.id)
        self.assertEqual(
            (project.dir / restored_again.image_path).read_bytes(), original)
        self.assertEqual(project.source_layer_id, raster.id)


class RasterOwnershipMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_projects_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)

    def tearDown(self):
        project_mod.PROJECTS_DIR = self.old_projects_dir
        self.tmp.cleanup()

    @staticmethod
    def _write_png(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (6, 4), "#204080").save(path, "PNG")

    def test_v2_migration_does_not_attach_deleted_global_source_to_blank_layer(self):
        project = project_mod.Project("legacy-blank")
        project.ensure_dirs()
        blank = project.composition.add_layer(
            BLANK_SVG, "Blank", "pathfinding", {})
        generated = project.composition.add_layer(
            BLANK_SVG, "Generated", "pathfinding", {"pfm_id": "spiral"})
        project.image_name = "source.png"
        legacy_path = project.dir / project.image_name
        self._write_png(legacy_path)
        manifest = project.to_dict()
        manifest["schema_version"] = 2
        manifest.pop("source_layer_id", None)
        (project.dir / "project.json").write_text(json.dumps(manifest))

        loaded = project_mod.Project.load(project.id)
        loaded_blank = next(
            layer for layer in loaded.composition.layers if layer.id == blank.id)
        loaded_generated = next(
            layer for layer in loaded.composition.layers
            if layer.id == generated.id
        )

        self.assertEqual(loaded_blank.image_path, "")
        self.assertTrue(loaded_generated.image_path)
        self.assertTrue(
            (loaded.dir / loaded_generated.image_path).is_file())
        self.assertIsNone(loaded.source_layer_id)
        self.assertIsNone(loaded.image_path)
        self.assertFalse(legacy_path.exists())

    def test_v3_load_repairs_shared_and_illegal_raster_references(self):
        project = project_mod.Project("corrupt-v3")
        project.ensure_dirs()
        shared = project.dir / "layers/shared.png"
        self._write_png(shared)
        pathfinding = project.composition.add_layer(
            BLANK_SVG, "Path", "pathfinding", {})
        generator = project.composition.add_layer(
            BLANK_SVG, "Generator", "generate", {})
        pathfinding.image_path = "layers/shared.png"
        generator.image_path = "layers/shared.png"
        project.save()

        loaded = project_mod.Project.load(project.id)
        loaded_pathfinding = next(
            layer for layer in loaded.composition.layers
            if layer.id == pathfinding.id
        )
        loaded_generator = next(
            layer for layer in loaded.composition.layers
            if layer.id == generator.id
        )

        self.assertEqual(
            loaded_pathfinding.image_path,
            f"layers/{pathfinding.id}.png",
        )
        self.assertTrue(
            (loaded.dir / loaded_pathfinding.image_path).is_file())
        self.assertEqual(loaded_generator.image_path, "")
        self.assertFalse(shared.exists())


if __name__ == "__main__":
    unittest.main()
