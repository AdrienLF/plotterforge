"""Project.save() must be atomic and stamped with a schema version.

It used to be a bare write_text: a crash part way through truncated
project.json and took the whole project with it — layers, versions, regions.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import project as project_mod
from engine.composition import Composition


class AtomicSaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)

    def tearDown(self):
        project_mod.PROJECTS_DIR = self.old_dir
        self.tmp.cleanup()

    def test_save_writes_a_schema_version(self):
        p = project_mod.Project("atomic")
        p.save()
        data = json.loads((p.dir / "project.json").read_text())
        self.assertEqual(data["schema_version"], project_mod.SCHEMA_VERSION)

    def test_save_leaves_no_temp_file_behind(self):
        p = project_mod.Project("atomic")
        p.save()
        self.assertEqual(list(p.dir.glob("*.tmp")), [])

    def test_a_crash_mid_write_preserves_the_previous_manifest(self):
        p = project_mod.Project("atomic")
        p.name = "Good"
        p.save()

        # Blow up after the temp file is written but before it is renamed.
        p.name = "Doomed"
        with patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                p.save()

        # The committed manifest is still the old, complete one — not a
        # truncated half-write.
        data = json.loads((p.dir / "project.json").read_text())
        self.assertEqual(data["name"], "Good")

    def test_reload_round_trips_after_save(self):
        p = project_mod.Project("atomic")
        p.name = "Round Trip"
        p.area.width, p.area.height = 210.0, 297.0
        p.save()

        loaded = project_mod.Project.load("atomic")
        self.assertEqual(loaded.name, "Round Trip")
        self.assertEqual(loaded.area.width, 210.0)


class CompositionPageAliasTest(unittest.TestCase):
    def test_to_dict_does_not_alias_the_page_dict(self):
        comp = Composition()
        payload = comp.to_dict()
        comp.page["width"] = 999.0
        self.assertNotEqual(
            payload["page"]["width"], 999.0,
            "to_dict() handed out a live reference to Composition.page, so a "
            "later mutation reached back into an already-serialized payload",
        )


class CompositionAssetTransactionTest(unittest.TestCase):
    SVG_A = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" '
        'viewBox="0 0 10 10"><path d="M0 0L10 10"/></svg>'
    )
    SVG_B = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" '
        'viewBox="0 0 10 10"><path d="M0 10L10 0"/></svg>'
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)

    def tearDown(self):
        project_mod.PROJECTS_DIR = self.old_dir
        self.tmp.cleanup()

    def _saved_project(self):
        project = project_mod.Project("layers")
        layer = project.composition.add_layer(
            self.SVG_A, "Layer", "svg", {},
        )
        project.save_composition_layers()
        return project, layer

    def test_layer_body_uses_a_content_addressed_path(self):
        project, layer = self._saved_project()

        self.assertTrue(layer.svg_path.startswith(f"layers/{layer.id}-"))
        self.assertEqual((project.dir / layer.svg_path).read_text(), self.SVG_A)

    def test_manifest_failure_preserves_the_previous_layer_snapshot(self):
        project, layer = self._saved_project()
        committed_manifest = (project.dir / "project.json").read_text()
        committed_path = layer.svg_path

        layer.svg = self.SVG_B
        with patch.object(project, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                project.save_composition_layers()

        self.assertEqual((project.dir / "project.json").read_text(), committed_manifest)
        self.assertEqual((project.dir / committed_path).read_text(), self.SVG_A)
        self.assertEqual(
            layer.svg_path,
            committed_path,
            "a failed commit must restore the in-memory manifest path",
        )

    def test_obsolete_layer_body_is_removed_only_after_commit(self):
        project, layer = self._saved_project()
        old_path = project.dir / layer.svg_path

        layer.svg = self.SVG_B
        project.save_composition_layers()

        self.assertNotEqual(project.dir / layer.svg_path, old_path)
        self.assertFalse(old_path.exists())
        self.assertEqual((project.dir / layer.svg_path).read_text(), self.SVG_B)
        manifest = json.loads((project.dir / "project.json").read_text())
        self.assertEqual(
            manifest["composition"]["layers"][0]["svg_path"],
            layer.svg_path,
        )


if __name__ == "__main__":
    unittest.main()
