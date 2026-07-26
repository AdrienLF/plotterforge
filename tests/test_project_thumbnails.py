import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import project as project_mod
from web.services import thumbnails
import web.server as server


def _svg(path_d: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" '
        f'viewBox="0 0 100 100"><path d="{path_d}" fill="none" stroke="black"/></svg>'
    )


class ProjectThumbnailTest(unittest.TestCase):
    """The project-browser preview: rendered once, cached, never stale."""

    def setUp(self):
        self._orig_dir = project_mod.PROJECTS_DIR
        self._orig_project = server.SESSION.project
        self._tmp = tempfile.TemporaryDirectory()
        project_mod.PROJECTS_DIR = Path(self._tmp.name)
        server.SESSION.project = project_mod.create_project("Start")
        server._process_thread = None
        server._plot_thread = None
        self.client = server.app.test_client()

    def tearDown(self):
        project_mod.PROJECTS_DIR = self._orig_dir
        server.SESSION.project = self._orig_project
        self._tmp.cleanup()

    def _with_artwork(self, name="Drawn", path_d="M10 10 L90 90"):
        project = project_mod.create_project(name)
        project.composition.add_layer(_svg(path_d), "Line", "svg", {})
        project.save_composition_layers()
        return project

    def _get(self, pid):
        return self.client.get(f"/api/projects/{pid}/thumbnail")

    # ── rendering ───────────────────────────────────────────────────────────

    def test_renders_a_png_for_a_project_with_artwork(self):
        project = self._with_artwork()

        response = self._get(project.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.data.startswith(b"\x89PNG"))
        self.assertEqual(len(list(project.thumb_dir.glob("*.png"))), 1)

    def test_renders_a_project_that_was_never_opened(self):
        # The browser shows every project on disk, not just the current one.
        project = self._with_artwork("Cold")
        self.assertNotEqual(server.SESSION.project.id, project.id)

        self.assertEqual(self._get(project.id).status_code, 200)

    def test_project_with_no_visible_layers_has_no_thumbnail(self):
        project = self._with_artwork("Hidden")
        project.composition.layers[0].visible = False
        project.save_composition_layers()

        self.assertEqual(self._get(project.id).status_code, 204)

    def test_project_with_no_plottable_geometry_has_no_thumbnail(self):
        # A layer that composes to an empty page — visible, but nothing to draw.
        project = project_mod.create_project("Empty")
        project.composition.add_layer(_svg(""), "Blank", "svg", {})
        project.save_composition_layers()

        self.assertEqual(self._get(project.id).status_code, 204)

    def test_unknown_project_404s(self):
        self.assertEqual(self._get("nope").status_code, 404)

    def test_a_layer_that_cannot_render_leaves_one_blank_card(self):
        # One broken project must not fail the whole grid.
        project = self._with_artwork("Broken")
        with patch.object(thumbnails, "_render", side_effect=ValueError("boom")):
            response = self._get(project.id)

        self.assertEqual(response.status_code, 204)

    # ── caching ─────────────────────────────────────────────────────────────

    def test_second_request_reuses_the_cached_render(self):
        project = self._with_artwork()
        self._get(project.id)

        with patch.object(thumbnails, "_render") as render:
            self.assertEqual(self._get(project.id).status_code, 200)

        render.assert_not_called()

    def test_changing_the_artwork_replaces_the_cached_file(self):
        project = self._with_artwork()
        self._get(project.id)
        before = {path.name for path in project.thumb_dir.glob("*.png")}

        project.composition.layers[0].svg = _svg("M10 90 L90 10")
        project.save_composition_layers()
        self.assertEqual(self._get(project.id).status_code, 200)

        after = {path.name for path in project.thumb_dir.glob("*.png")}
        self.assertEqual(len(after), 1)  # the stale render is pruned
        self.assertNotEqual(before, after)

    def test_renaming_keeps_the_cached_thumbnail(self):
        # Renaming rewrites project.json but changes nothing about the artwork,
        # so it must not cost a re-render.
        project = self._with_artwork("Before")
        self._get(project.id)

        self.client.patch(f"/api/projects/{project.id}", json={"name": "After"})

        with patch.object(thumbnails, "_render") as render:
            self.assertEqual(self._get(project.id).status_code, 200)

        render.assert_not_called()

    def test_signature_ignores_the_project_name(self):
        project = self._with_artwork("Before")
        signature = thumbnails.thumbnail_signature(project)

        project.name = "After"
        project.save()

        self.assertEqual(thumbnails.thumbnail_signature(project), signature)


if __name__ == "__main__":
    unittest.main()
