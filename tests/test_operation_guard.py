"""A project switch must not land in the middle of running work.

The guard used to inspect only _process_thread and _plot_thread. Per-layer
pathfinding runs straight in the Flask request thread and can take minutes, so
it was invisible: a switch mid-generate left the handler holding a layer from
the old project while fresh state reads returned the new one. The completed
result could be lost, unrelated new-project state could be saved, and
process-global drawing state could cross projects.

The registry now lives on the Session — the same object whose `lock` the
transition takes — so "is the app busy?" has one answer rather than one per
caller. web.server only renders that answer as a 409.
"""
import io
import threading
import unittest
import unittest.mock

from PIL import Image

from engine.canvas import DrawingArea
from engine.composition import Composition
from engine.pens import DrawingSet
from web import server
from web.routes import artifacts
from web.session import SESSION, Session

LAYER = ('<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" '
         'viewBox="0 0 210 297"><path d="M0 0 L10 0"/></svg>')


class _TempProject:
    """A project the guard tests can write to without touching the workspace."""

    id = "temp"

    def __init__(self):
        self.composition = Composition()
        self.drawing_set = DrawingSet()
        self.area = DrawingArea()
        self.pfm_id = "voronoi_stippling"
        self.params = {}
        self.versions = []

    def save_composition_layers(self):
        pass

    def save(self):
        pass

    def set_image(self, data, filename):
        pass

    def set_layer_image(self, layer, data, filename):
        pass

    def activate_source_layer(self, layer, filename):
        pass

    def add_version(self, thumbnail, name="", notes=""):
        class Version:
            def to_dict(self):
                return {"id": "v1", "name": name}

        version = Version()
        self.versions.append(version)
        return version


class OperationRegistryTest(unittest.TestCase):
    def setUp(self):
        self.session = Session()

    def test_registry_is_idle_when_nothing_runs(self):
        self.assertIsNone(self.session.busy_reason())

    def test_operation_is_tracked_for_its_duration(self):
        with self.session.operation("path finding"):
            self.assertEqual(self.session.busy_reason(), "path finding")
        self.assertIsNone(self.session.busy_reason())

    def test_operation_is_released_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.session.operation("an export"):
                raise RuntimeError("boom")
        self.assertIsNone(self.session.busy_reason(),
                          "an operation that raised must not stay registered")

    def test_nested_operations_each_release(self):
        with self.session.operation("an export"):
            with self.session.operation("path finding"):
                self.assertIsNotNone(self.session.busy_reason())
            self.assertIsNotNone(self.session.busy_reason(),
                                 "inner exit must not clear the outer operation")
        self.assertIsNone(self.session.busy_reason())

    def test_concurrent_operations_are_counted_independently(self):
        started = threading.Event()
        release = threading.Event()

        def worker():
            with self.session.operation("path finding"):
                started.set()
                release.wait(timeout=5)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        started.wait(timeout=5)
        self.assertIsNotNone(self.session.busy_reason())
        release.set()
        t.join(timeout=5)
        self.assertIsNone(self.session.busy_reason())

    def test_yields_the_project_it_started_under(self):
        with self.session.operation("path finding") as project:
            self.assertIs(project, self.session.project)

    def test_a_live_worker_makes_the_session_busy(self):
        running = False
        self.session.watch_worker("a plot", lambda: running)

        self.assertIsNone(self.session.busy_reason())

        running = True
        self.assertEqual(self.session.busy_reason(), "a plot")

    def test_a_worker_outranks_a_sync_operation_in_the_reason(self):
        self.session.watch_worker("a plot", lambda: True)

        with self.session.operation("an export"):
            self.assertEqual(self.session.busy_reason(), "a plot")

    def test_operation_registration_waits_for_project_transition_lock(self):
        attempting = threading.Event()
        entered = threading.Event()
        release = threading.Event()

        def worker():
            attempting.set()
            with self.session.operation("path finding"):
                entered.set()
                release.wait(timeout=5)

        self.session.lock.acquire()
        thread = threading.Thread(target=worker, daemon=True)
        try:
            thread.start()
            self.assertTrue(attempting.wait(timeout=5))
            self.assertFalse(
                entered.wait(timeout=0.1),
                "an operation must not capture a project during a transition",
            )
        finally:
            self.session.lock.release()

        self.assertTrue(entered.wait(timeout=5))
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())


class TransitionGuardTest(unittest.TestCase):
    """web.server's rendering of the session's answer."""

    def test_guard_allows_a_switch_when_idle(self):
        self.assertIsNone(server._project_transition_blocked())

    def test_guard_blocks_while_a_sync_operation_is_running(self):
        # jsonify() needs an application context.
        with server.app.app_context():
            with SESSION.operation("an export"):
                blocked = server._project_transition_blocked()
                payload, status = blocked
        self.assertEqual(status, 409)
        self.assertIn("an export", payload.get_json()["error"])

    def test_guard_still_sees_background_threads(self):
        """The pre-existing thread checks must keep working (test_projects.py
        injects duck-typed .is_alive() stubs, so don't tighten the type)."""
        class AliveThread:
            def is_alive(self):
                return True

        old = server._process_thread
        server._process_thread = AliveThread()
        try:
            with server.app.app_context():
                blocked = server._project_transition_blocked()
                self.assertIsNotNone(blocked)
                self.assertIn("a drawing run", blocked[0].get_json()["error"])
        finally:
            server._process_thread = old


class RegisteredHandlersTest(unittest.TestCase):
    """Every handler slow enough to overlap a project switch must register.

    Path finding was the first one found; export, saving a version and
    importing an image are the rest. Each asserts what the session would answer
    *while the slow part runs* — an unregistered handler answers None, and a
    switch landing in the middle of it becomes a race instead of a 409.
    """

    def setUp(self):
        self.old_project = SESSION.project
        self.old_dirty = SESSION.composition_dirty
        self.old_svg = SESSION.current_svg
        SESSION.project = _TempProject()
        SESSION.current_svg = None
        SESSION.composition_dirty = True   # compose from the temp project
        self.client = server.app.test_client()
        self.reasons = []

    def tearDown(self):
        SESSION.project = self.old_project
        SESSION.composition_dirty = self.old_dirty
        SESSION.current_svg = self.old_svg

    def _record(self, *args, **kwargs):
        self.reasons.append(SESSION.busy_reason())

    def test_export_registers_for_as_long_as_it_composes(self):
        SESSION.project.composition.add_layer(LAYER, "A", "svg", {})

        with unittest.mock.patch.object(
                artifacts, "compose_visible_svg",
                side_effect=lambda *a, **k: (self._record(), LAYER)[1]):
            response = self.client.get("/api/export")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.reasons, ["an export"])

    def test_saving_a_version_registers_while_it_flattens_the_page(self):
        SESSION.project.composition.add_layer(LAYER, "A", "svg", {})

        with unittest.mock.patch.object(
                artifacts, "render_polyline_thumbnail",
                side_effect=lambda *a, **k: (self._record(), "thumb.png")[1]):
            response = self.client.post("/api/versions", json={"name": "v1"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.reasons, ["saving a version"])

    def test_importing_an_image_registers_while_it_writes_the_project(self):
        SESSION.project.save_composition_layers = self._record
        png = io.BytesIO()
        Image.new("RGB", (8, 8), "white").save(png, "PNG")
        png.seek(0)

        response = self.client.post(
            "/api/image",
            data={"file": (png, "photo.png")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.reasons, ["an image import"])


class ProjectIdentityTest(unittest.TestCase):
    def setUp(self):
        self.session = Session()

    def test_unchanged_project_is_not_flagged(self):
        self.assertFalse(self.session.project_changed(self.session.project))

    def test_a_different_project_is_flagged(self):
        class Other:
            id = "other"

        self.assertTrue(self.session.project_changed(Other()))

    def test_save_is_skipped_when_the_project_changed(self):
        saved = []

        class Other:
            id = "other"
            def save_composition_layers(self):
                saved.append(True)

        self.assertFalse(self.session.save_layers_if_current(Other()))
        self.assertEqual(saved, [],
                         "must not write a stale project's layers to disk")

    def test_save_runs_for_the_open_project(self):
        saved = []

        class Current:
            id = "current"
            def save_composition_layers(self):
                saved.append(True)

        self.session.project = Current()

        self.assertTrue(self.session.save_layers_if_current(self.session.project))
        self.assertEqual(saved, [True])


if __name__ == "__main__":
    unittest.main()
