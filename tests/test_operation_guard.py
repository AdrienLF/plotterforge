"""A project switch must not land in the middle of synchronous work.

_project_transition_blocked() used to inspect only _process_thread and
_plot_thread. Per-layer pathfinding runs straight in the Flask request thread
and can take minutes, so it was invisible to the guard: a switch mid-generate
left the handler holding a layer from the old project while fresh state reads
returned the new one. The completed result could be lost, unrelated new-project
state could be saved, and process-global drawing state could cross projects.
"""
import threading
import unittest

from web import server


class OperationRegistryTest(unittest.TestCase):
    def tearDown(self):
        with server._operations_lock:
            server._operations.clear()

    def test_registry_is_empty_when_idle(self):
        self.assertFalse(server._busy_operations())

    def test_operation_is_tracked_for_its_duration(self):
        self.assertFalse(server._busy_operations())
        with server.track_operation():
            self.assertTrue(server._busy_operations())
        self.assertFalse(server._busy_operations())

    def test_operation_is_released_on_exception(self):
        with self.assertRaises(RuntimeError):
            with server.track_operation():
                raise RuntimeError("boom")
        self.assertFalse(server._busy_operations(),
                         "an operation that raised must not stay registered")

    def test_nested_operations_each_release(self):
        with server.track_operation():
            with server.track_operation():
                self.assertTrue(server._busy_operations())
            self.assertTrue(server._busy_operations(),
                            "inner exit must not clear the outer operation")
        self.assertFalse(server._busy_operations())

    def test_concurrent_operations_are_counted_independently(self):
        started = threading.Event()
        release = threading.Event()

        def worker():
            with server.track_operation():
                started.set()
                release.wait(timeout=5)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        started.wait(timeout=5)
        self.assertTrue(server._busy_operations())
        release.set()
        t.join(timeout=5)
        self.assertFalse(server._busy_operations())

    def test_yields_the_project_it_started_under(self):
        with server.track_operation() as project:
            self.assertIs(project, server.SESSION.project)

    def test_operation_registration_waits_for_project_transition_lock(self):
        attempting = threading.Event()
        entered = threading.Event()
        release = threading.Event()

        def worker():
            attempting.set()
            with server.track_operation():
                entered.set()
                release.wait(timeout=5)

        server.SESSION.lock.acquire()
        thread = threading.Thread(target=worker, daemon=True)
        try:
            thread.start()
            self.assertTrue(attempting.wait(timeout=5))
            self.assertFalse(
                entered.wait(timeout=0.1),
                "an operation must not capture a project during a transition",
            )
        finally:
            server.SESSION.lock.release()

        self.assertTrue(entered.wait(timeout=5))
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())


class TransitionGuardTest(unittest.TestCase):
    def tearDown(self):
        with server._operations_lock:
            server._operations.clear()

    def test_guard_allows_a_switch_when_idle(self):
        self.assertIsNone(server._project_transition_blocked())

    def test_guard_blocks_while_a_sync_operation_is_running(self):
        # jsonify() needs an application context.
        with server.app.app_context():
            with server.track_operation():
                blocked = server._project_transition_blocked()
        self.assertIsNotNone(blocked, "a running sync operation must block a switch")
        _, status = blocked
        self.assertEqual(status, 409)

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
                self.assertIsNotNone(server._project_transition_blocked())
        finally:
            server._process_thread = old


class ProjectIdentityTest(unittest.TestCase):
    def tearDown(self):
        with server._operations_lock:
            server._operations.clear()

    def test_unchanged_project_is_not_flagged(self):
        self.assertFalse(server.operation_project_changed(server.SESSION.project))

    def test_a_different_project_is_flagged(self):
        class Other:
            id = "other"

        self.assertTrue(server.operation_project_changed(Other()))

    def test_save_is_skipped_when_the_project_changed(self):
        saved = []

        class Other:
            id = "other"
            def save_composition_layers(self):
                saved.append(True)

        self.assertFalse(server._save_layers_if_current(Other()))
        self.assertEqual(saved, [],
                         "must not write a stale project's layers to disk")


if __name__ == "__main__":
    unittest.main()
