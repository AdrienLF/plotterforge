"""Exclusive ownership of the plotter's serial port.

Before this lock existed, /api/manual opened the device directly while a plot
worker held it through its own PlotterConn. Every manual command begins with
'$X' (alarm unlock) and 'home' sends '$H' — either one landing mid-plot clears
the plot's alarm state or drags the head across the drawing.
"""
import os
import unittest

os.environ['PLOTTER_FAKE_SERIAL'] = '1'
from plotter import grbl  # noqa: E402
from web import server  # noqa: E402  (env must be set before import)


class SerialLockTest(unittest.TestCase):
    def setUp(self):
        server._FAKE_SERIAL_WRITES.clear()
        self.client = server.app.test_client()
        self.assertFalse(server._serial_lock.locked(),
                         'a previous test leaked the serial lock')

    def tearDown(self):
        if server._serial_lock.locked():
            server._serial_lock.release()
        server._FAKE_SERIAL_WRITES.clear()

    # ── /api/manual ──────────────────────────────────────────────────────────

    def test_manual_refused_while_port_is_owned(self):
        server._serial_lock.acquire()  # stand in for a running plot
        try:
            r = self.client.post('/api/manual', json={'cmd': 'home'})
        finally:
            server._serial_lock.release()

        self.assertEqual(r.status_code, 409)
        self.assertIn('busy', r.get_json()['error'].lower())
        # The whole point: nothing reached the device.
        self.assertEqual(server._FAKE_SERIAL_WRITES, [])

    def test_manual_works_when_port_is_free(self):
        r = self.client.post('/api/manual', json={'cmd': 'pen_up'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('$X', server._FAKE_SERIAL_WRITES)
        self.assertFalse(server._serial_lock.locked())

    def test_manual_releases_the_lock_when_the_command_raises(self):
        # The old handler closed the port on the success path only, so a raising
        # command leaked the FD — and would now leak the lock with it.
        def boom(*a, **kw):
            raise RuntimeError('device exploded')

        real = server.open_serial
        server.open_serial = boom
        try:
            r = self.client.post('/api/manual', json={'cmd': 'home'})
        finally:
            server.open_serial = real

        self.assertEqual(r.status_code, 500)
        self.assertFalse(server._serial_lock.locked())

    # ── PlotterConn ──────────────────────────────────────────────────────────

    def test_plotter_conn_owns_the_port_then_releases_it(self):
        conn = server.PlotterConn('x', dict(server.DEFAULTS))
        self.assertTrue(server._serial_lock.locked())
        conn.close()
        self.assertFalse(server._serial_lock.locked())

    def test_plotter_conn_close_is_idempotent(self):
        conn = server.PlotterConn('x', dict(server.DEFAULTS))
        conn.close()
        conn.close()  # must not release a lock it no longer owns
        self.assertFalse(server._serial_lock.locked())

    def test_plotter_conn_does_not_strand_the_lock_when_open_fails(self):
        def boom(*a, **kw):
            raise RuntimeError('no such port')

        # Patch where the name is looked up: PlotterConn lives in plotter.grbl
        # and resolves open_serial in that module's namespace, so rebinding
        # server.open_serial (an alias) would not reach it.
        real = grbl.open_serial
        grbl.open_serial = boom
        try:
            with self.assertRaises(RuntimeError):
                server.PlotterConn('x', dict(server.DEFAULTS))
        finally:
            grbl.open_serial = real

        self.assertFalse(server._serial_lock.locked())

    def test_manual_refused_while_a_plotter_conn_is_open(self):
        """The end-to-end shape of the bug: a live connection blocks manual."""
        conn = server.PlotterConn('x', dict(server.DEFAULTS))
        try:
            server._FAKE_SERIAL_WRITES.clear()
            r = self.client.post('/api/manual', json={'cmd': 'home'})
        finally:
            conn.close()

        self.assertEqual(r.status_code, 409)
        self.assertNotIn('$H', server._FAKE_SERIAL_WRITES)
        self.assertNotIn('$X', server._FAKE_SERIAL_WRITES)


if __name__ == '__main__':
    unittest.main()
