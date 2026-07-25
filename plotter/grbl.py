"""Grbl serial transport.

The physical layer: opening the port, holding it exclusively, and speaking
G-code. No Flask, no project model, no event bus — cancellation and logging are
injected, so this can be driven from a script or a test as easily as from the
plot worker.

The exclusive lock lives here because this module is the only thing that opens
the device. Two owners at once meant a manual '$X' could clear a plot's alarm
state, or a manual '$H' could home the head across a drawing in progress.
"""

from __future__ import annotations

import os
import threading
import time

import serial

# Exactly one owner of the serial device at a time. Deliberately not inside
# open_serial(): tests call that bare, with no matching close, and would strand
# the lock.
_serial_lock = threading.Lock()
# A manual command holds the port for at most one homing cycle (~30s), so this
# outlasts the worst legitimate wait without ever hanging a worker forever.
ACQUIRE_TIMEOUT = 35.0


def serial_lock():
    """The process-wide port lock, for callers that need it directly
    (e.g. an HTTP handler refusing a manual command while a plot runs)."""
    return _serial_lock


FAKE_SERIAL_WRITES = []  # decoded command lines captured for test assertions (K7)


class _FakeGrbl:
    """Minimal pyserial stand-in that speaks just enough Grbl to satisfy
    PlotterConn / the /api/manual handler: every command line gets an 'ok',
    and a '?' status query gets an Idle status report."""

    def __init__(self):
        self._out = bytearray()

    def write(self, data):
        if data == b'\x18':  # soft-reset: no reply expected
            return len(data)
        for line in bytes(data).decode('utf-8', 'replace').splitlines():
            line = line.strip()
            if not line:
                continue
            FAKE_SERIAL_WRITES.append(line)
            if line == '?':
                self._out += b'<Idle|MPos:0.000,0.000,0.000|FS:0,0>\r\n'
            else:
                self._out += b'ok\r\n'
        return len(data)

    def readline(self):
        nl = self._out.find(b'\n')
        if nl < 0:
            chunk, self._out = bytes(self._out), bytearray()
            return chunk
        chunk, self._out = bytes(self._out[:nl + 1]), self._out[nl + 1:]
        return chunk

    def read(self, n=1):
        chunk, self._out = bytes(self._out[:n]), self._out[n:]
        return chunk

    @property
    def in_waiting(self):
        return len(self._out)

    def close(self):
        pass


def open_serial(port, timeout=0.1):
    """Open a plotter connection.

    Accepts a local device path ('/dev/ttyACM0', '/Users/me/.idraw-tty') or a
    pyserial URL — notably 'socket://HOST:PORT' to reach a plotter shared over
    the network (e.g. a Raspberry Pi running the socat bridge in bridge/).
    """
    if os.environ.get('PLOTTER_FAKE_SERIAL'):
        return _FakeGrbl()
    if '://' in str(port):
        return serial.serial_for_url(port, baudrate=115200, timeout=timeout)
    return serial.Serial(port, 115200, timeout=timeout)


class SerialBusy(RuntimeError):
    """The plotter's serial port is already owned by someone else."""


class PlotterConn:
    """Exclusive owner of the serial port for its whole lifetime.

    Takes ``_serial_lock`` in ``__init__`` and releases it in ``close()``, so the
    device has exactly one owner from connect to disconnect. The lock is
    deliberately *not* inside ``open_serial()`` — tests call that bare, with no
    matching close, and would strand it.
    """

    def __init__(self, port, settings, stop_event=None, log=None):
        # Injected rather than read from server globals: the transport has
        # no opinion about how progress is reported or how a stop is
        # signalled, which is what lets it be driven from a test or a script.
        self._stop_event = stop_event
        self._log = log if log is not None else (lambda msg: None)
        if not _serial_lock.acquire(timeout=ACQUIRE_TIMEOUT):
            raise SerialBusy('Plotter busy — the serial port is already in use.')
        self._owns_port = True
        try:
            self.ser = open_serial(port, timeout=0.1)
            self.cfg = settings
            time.sleep(2)
            self.ser.read(self.ser.in_waiting or 0)
        except BaseException:
            # Never strand the lock when opening the device itself fails.
            self._release()
            raise

    def _stopped(self) -> bool:
        return self._stop_event is not None and self._stop_event.is_set()

    def _release(self):
        if self._owns_port:
            self._owns_port = False
            _serial_lock.release()

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass
        finally:
            self._release()

    def _send(self, cmd, timeout=60):
        self.ser.write((cmd + '\n').encode())
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self._stopped():
                self.ser.write(b'\x18')  # Grbl soft-reset: clears motion queue instantly
                raise RuntimeError('__stopped__')
            line = self.ser.readline().decode('utf-8', 'replace').strip()
            if not line:
                continue
            if line.lower() == 'ok':
                return
            self._log(f'{cmd} → {line}')
            if 'ALARM' in line or 'error' in line:
                raise RuntimeError(f'Grbl: {line}')
        raise TimeoutError(f'No ok for: {cmd!r}')

    def home(self):
        self._send('$X', timeout=5)
        self.ser.write(b'$H\n')
        t0 = time.time()
        while time.time() - t0 < 30:
            if self._stopped():
                self.ser.write(b'\x18')
                raise RuntimeError('__stopped__')
            line = self.ser.readline().decode('utf-8', 'replace').strip()
            if not line:
                continue
            self._log(f'[homing] {line}')
            if line.lower() == 'ok':
                return
            if 'ALARM' in line or 'error' in line:
                raise RuntimeError(f'Homing: {line}')
        raise TimeoutError('Homing timed out')

    def init(self):
        self._send('G21')
        self._send('G90')

    def pen_up(self):
        z = self.cfg['pen_pos_up']
        r = self.cfg['pen_rate_raise']
        self._send(f'G00 Z{z} F{r}')
        d = self.cfg['pen_delay_up']
        if d > 0:
            self._send(f'G04 P{d / 1000:.3f}')

    def pen_down(self):
        z = self.cfg['pen_pos_down']
        r = self.cfg['pen_rate_lower']
        self._send(f'G00 Z{z} F{r}')
        d = self.cfg['pen_delay_down']
        if d > 0:
            self._send(f'G04 P{d / 1000:.3f}')

    def move(self, x, y):
        self._send(f'G00 X{x:.3f} Y{y:.3f} F{self.cfg["speed_penup"]}')

    def draw(self, x, y):
        self._send(f'G01 X{x:.3f} Y{y:.3f} F{self.cfg["speed_pendown"]}')

    def arc(self, cx, cy, r):
        """Draw a full circle as one native Grbl G2.

        Assumes the pen is already down at the ring's start point (cx + r, cy),
        so the centre offset is I=-r, J=0 and the move returns to the start.
        """
        self._send(f'G02 I{-r:.3f} J0 F{self.cfg["speed_pendown"]}')

