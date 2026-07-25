"""Plotter settings and direct machine-control HTTP routes."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from flask import Blueprint, jsonify, request


@dataclass(frozen=True)
class MachineRouteDeps:
    settings: dict
    defaults: dict
    save_settings: Callable[[dict], None]
    port_presets: list[dict]
    serial_lock: Any
    open_serial: Callable[..., Any]
    fake_serial_writes: list[str]
    expose_test_routes: bool = False


def create_machine_routes(deps: MachineRouteDeps) -> Blueprint:
    routes = Blueprint("machine", __name__)
    settings = deps.settings

    @routes.route("/api/settings", methods=["GET", "POST"])
    def settings_route():
        if request.method == "POST":
            data = request.json or {}
            for key, value in data.items():
                if key not in deps.defaults:
                    continue
                reference = deps.defaults[key]
                if isinstance(reference, bool):
                    settings[key] = bool(value)
                elif isinstance(reference, int):
                    settings[key] = int(float(value))
                elif isinstance(reference, float):
                    settings[key] = float(value)
                else:
                    settings[key] = value
            deps.save_settings(settings)
            return jsonify(ok=True, cfg=settings)

        # Shortcut buttons in the Setup tab come from the backend so addresses
        # are configured once rather than repeated in Svelte.
        return jsonify({**settings, "port_presets": deps.port_presets})

    @routes.post("/api/manual")
    def manual():
        data = request.json or {}
        command = data.get("cmd")
        # Manual commands begin with '$X', and home sends '$H'. Refuse instead
        # of queueing if a plot owns the device: either command landing mid-plot
        # can alter alarm state or drag the head across the drawing.
        if not deps.serial_lock.acquire(blocking=False):
            return jsonify(error="Plotter busy — a plot is running."), 409

        serial_port = None
        try:
            serial_port = deps.open_serial(settings["port"], timeout=5)
            time.sleep(2)
            if serial_port.in_waiting:
                serial_port.read(serial_port.in_waiting)

            def send(gcode, timeout=10):
                serial_port.write((gcode + "\n").encode())
                started = time.time()
                while time.time() - started < timeout:
                    line = (
                        serial_port.readline()
                        .decode("utf-8", "replace")
                        .strip()
                    )
                    if line.lower() == "ok":
                        return line
                return ""

            send("$X")
            result = {}

            if command == "home":
                serial_port.write(b"$H\n")
                started = time.time()
                while time.time() - started < 30:
                    line = (
                        serial_port.readline()
                        .decode("utf-8", "replace")
                        .strip()
                    )
                    if line.lower() == "ok":
                        break
            elif command == "pen_up":
                send("G21")
                send("G90")
                send(
                    f"G00 Z{settings['pen_pos_up']} "
                    f"F{settings['pen_rate_raise']}"
                )
            elif command == "pen_down":
                send("G21")
                send("G90")
                send(
                    f"G00 Z{settings['pen_pos_down']} "
                    f"F{settings['pen_rate_lower']}"
                )
            elif command == "motors_off":
                send("$SLP")
            elif command == "walk":
                dx = float(data.get("dx", 0))
                dy = float(data.get("dy", 0))
                send("G21")
                send("G91")
                send(
                    f"G00 X{dx:.2f} Y{-dy:.2f} "
                    f"F{settings['speed_penup']}"
                )
                send("G90")
            elif command == "status":
                serial_port.write(b"?\n")
                time.sleep(0.3)
                result["status"] = (
                    serial_port.read(serial_port.in_waiting)
                    .decode("utf-8", "replace")
                    .strip()
                )
            elif command == "cycle_pen":
                send("G21")
                send("G90")
                send(
                    f"G00 Z{settings['pen_pos_down']} "
                    f"F{settings['pen_rate_lower']}"
                )
                time.sleep(0.5)
                send(
                    f"G00 Z{settings['pen_pos_up']} "
                    f"F{settings['pen_rate_raise']}"
                )

            return jsonify(ok=True, **result)
        except Exception as exc:
            return jsonify(error=str(exc)), 500
        finally:
            if serial_port is not None:
                try:
                    serial_port.close()
                except Exception:
                    pass
            deps.serial_lock.release()

    if deps.expose_test_routes:

        @routes.route("/api/_test/serial-log", methods=["GET", "DELETE"])
        def test_serial_log():
            if request.method == "DELETE":
                deps.fake_serial_writes.clear()
                return jsonify(ok=True)
            return jsonify(writes=list(deps.fake_serial_writes))

    return routes

