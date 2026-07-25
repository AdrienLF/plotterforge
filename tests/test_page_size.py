"""One canonical page size.

The drawing area is authoritative; Composition.page is derived from it.

Before this, nothing in the codebase ever wrote Composition.page — it kept its
A3 default from birth while DrawingArea was the thing the user edited and the
thing that drove generation sizing. Choosing A4 resampled the drawing for A4
while the viewport and the exported SVG stayed A3.
"""
import json
import tempfile
import unittest
from pathlib import Path

from engine import project as project_mod
from engine.canvas import AREA_PRESETS, DrawingArea
from engine.composition import A3_PAGE, Composition


class PageDerivationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)

    def tearDown(self):
        project_mod.PROJECTS_DIR = self.old_dir
        self.tmp.cleanup()

    def test_page_follows_the_drawing_area(self):
        p = project_mod.Project("page")
        a4w, a4h = AREA_PRESETS["A4"]
        p.area.width, p.area.height = a4w, a4h
        p.sync_page_from_area()

        self.assertEqual(p.composition.page["width"], a4w)
        self.assertEqual(p.composition.page["height"], a4h)
        self.assertEqual(p.composition.page["units"], "mm")

    def test_non_mm_units_are_converted(self):
        p = project_mod.Project("page")
        p.area = DrawingArea(units="cm", width=21.0, height=29.7)
        p.sync_page_from_area()

        self.assertAlmostEqual(p.composition.page["width"], 210.0, places=3)
        self.assertAlmostEqual(p.composition.page["height"], 297.0, places=3)

    def test_landscape_orientation_is_applied(self):
        p = project_mod.Project("page")
        a4w, a4h = AREA_PRESETS["A4"]
        p.area = DrawingArea(units="mm", width=a4w, height=a4h,
                             orientation="landscape")
        p.sync_page_from_area()

        # page_size_mm swaps so the wider edge leads.
        self.assertEqual(p.composition.page["width"], a4h)
        self.assertEqual(p.composition.page["height"], a4w)

    def test_derivation_is_idempotent(self):
        p = project_mod.Project("page")
        p.area.width, p.area.height = AREA_PRESETS["A5"]
        p.sync_page_from_area()
        once = dict(p.composition.page)
        p.sync_page_from_area()
        self.assertEqual(p.composition.page, once)


class LegacyProjectMigrationTest(unittest.TestCase):
    """A project saved before the two were linked: area A4, page still A3."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)

        a4w, a4h = AREA_PRESETS["A4"]
        self.a4 = (a4w, a4h)
        pdir = Path(self.tmp.name) / "legacy"
        pdir.mkdir(parents=True)
        (pdir / "project.json").write_text(json.dumps({
            "id": "legacy",
            "name": "Legacy",
            "area": {**DrawingArea().to_dict(), "width": a4w, "height": a4h},
            "composition": {"page": dict(A3_PAGE), "layers": []},
        }))

    def tearDown(self):
        project_mod.PROJECTS_DIR = self.old_dir
        self.tmp.cleanup()

    def test_load_migrates_the_page_to_match_the_area(self):
        p = project_mod.Project.load("legacy")
        a4w, a4h = self.a4

        self.assertEqual(p.area.width, a4w)
        self.assertEqual(p.composition.page["width"], a4w,
                         "page should have adopted the drawing area on load")
        self.assertEqual(p.composition.page["height"], a4h)

    def test_migration_survives_a_save_load_round_trip(self):
        p = project_mod.Project.load("legacy")
        p.save()
        again = project_mod.Project.load("legacy")
        self.assertEqual(again.composition.page["width"], self.a4[0])
        self.assertEqual(
            json.loads((again.dir / "project.json").read_text())["schema_version"],
            project_mod.SCHEMA_VERSION,
        )


class ComposedOutputTest(unittest.TestCase):
    """The derived page must actually reach the rendered document."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = project_mod.PROJECTS_DIR
        project_mod.PROJECTS_DIR = Path(self.tmp.name)

    def tearDown(self):
        project_mod.PROJECTS_DIR = self.old_dir
        self.tmp.cleanup()

    def test_compose_uses_the_derived_page(self):
        from engine.composition import compose_visible_svg

        p = project_mod.Project("composed")
        a4w, a4h = AREA_PRESETS["A4"]
        p.area.width, p.area.height = a4w, a4h
        p.sync_page_from_area()
        p.composition.add_layer(
            '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" '
            'viewBox="0 0 10 10"><path d="M0,0 L10,10" stroke="#000"/></svg>',
            "L1", "svg", {},
        )

        svg = compose_visible_svg(p.composition)
        self.assertIn(f'width="{a4w:g}mm"', svg)
        self.assertIn(f'height="{a4h:g}mm"', svg)


class SettingsTest(unittest.TestCase):
    def test_paper_size_keys_are_gone_from_defaults(self):
        from web import server
        for dead in ("paper_width", "paper_height", "auto_rotate"):
            self.assertNotIn(dead, server.DEFAULTS)


if __name__ == "__main__":
    unittest.main()
