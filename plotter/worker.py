"""Single- and multi-pen plot execution.

The worker advances a durable job through parsing, homing, drawing, and
completion. Web concerns are callbacks: event publication, observability, and
the operator's pen-change confirmation.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


def progress_payload(
    done_segments,
    total_segments,
    done_shapes,
    total_shapes,
    started_at,
    now=None,
    estimated_seconds=None,
):
    now = time.time() if now is None else now
    elapsed = max(0.0, float(now) - float(started_at))
    total_segments = max(0, int(total_segments or 0))
    done_segments = min(total_segments, max(0, int(done_segments or 0)))
    total_shapes = max(0, int(total_shapes or 0))
    done_shapes = min(total_shapes, max(0, int(done_shapes or 0)))
    fraction = (done_segments / total_segments) if total_segments else 0.0

    remaining = None
    if total_segments:
        if done_segments > 0:
            remaining = (
                elapsed * (total_segments - done_segments) / done_segments
            )
        elif estimated_seconds is not None:
            remaining = max(0.0, float(estimated_seconds) - elapsed)

    return {
        "done": done_segments,
        "total": total_segments,
        "segments_remaining": total_segments - done_segments,
        "shapes_done": done_shapes,
        "shapes_total": total_shapes,
        "shapes_remaining": total_shapes - done_shapes,
        "elapsed_seconds": round(elapsed, 3),
        "remaining_seconds": (
            round(remaining, 3) if remaining is not None else None
        ),
        "progress_fraction": round(fraction, 4),
    }


@dataclass(frozen=True)
class PlotWorkerDeps:
    default_settings: Callable[[], dict]
    job_svg_bytes: Callable[[dict], bytes]
    checkpoint: Callable[..., dict]
    emit: Callable[..., None]
    resolve_polylines: Callable[..., list]
    placed_polylines: Callable[..., list]
    estimate_polylines: Callable[[list, dict], dict]
    open_plotter: Callable[[str, dict], Any]
    stop_event: Any
    pen_change_event: Any
    split_svg_pens: Callable[[bytes, list], list[dict]]
    wide_event: Callable[[str, str | None], Any]
    wait_pen_change: Callable[..., None]


class PlotWorker:
    def __init__(self, deps: PlotWorkerDeps):
        self.deps = deps

    def run(self, job, request_id=None):
        if job.get("pens") and len(job["pens"]) > 1:
            return self.run_multipen(job, request_id)
        deps = self.deps
        plotter = None
        done = 0
        wide = deps.wide_event("worker.plot", request_id)
        wide.set(resumed=bool(job.get("next_path") or job.get("next_copy")))
        try:
            svg_bytes = deps.job_svg_bytes(job)
            settings = job.get("settings") or deps.default_settings()
            placement = job.get("placement") or {"x": 0.0, "y": 0.0}
            wide.set(port=settings.get("port"))
            deps.checkpoint(job, status="running")

            deps.emit("state", state="parsing")
            deps.emit("log", msg="Parsing SVG…")

            def on_parse_progress(parsed, total):
                deps.emit("progress", done=parsed, total=total)

            polylines = deps.resolve_polylines(
                svg_bytes,
                settings,
                placement,
                on_progress=on_parse_progress,
            )
            if not polylines:
                deps.checkpoint(
                    job,
                    status="error",
                    error="No paths found in SVG.",
                )
                deps.emit("state", state="error")
                deps.emit("error", msg="No paths found in SVG.")
                wide.emit(
                    "error",
                    level=logging.ERROR,
                    error="No paths found in SVG.",
                )
                return

            # Parsing can take minutes, so claim the serial port only once
            # there is confirmed geometry to draw.
            deps.emit("state", state="homing")
            plotter = deps.open_plotter(settings["port"], settings)
            deps.emit("log", msg="Homing…")
            plotter.home()
            plotter.init()
            plotter.pen_up()
            deps.emit("log", msg="Homed.")

            copies = max(1, int(settings.get("copies", 1) or 1))
            segments_by_path = [
                max(0, len(polyline) - 1) for polyline in polylines
            ]
            prefix_segments = [0]
            for count in segments_by_path:
                prefix_segments.append(prefix_segments[-1] + count)
            total_per_copy = sum(len(polyline) - 1 for polyline in polylines)
            total = total_per_copy * copies
            total_shapes = len(polylines) * copies
            estimate = deps.estimate_polylines(polylines, settings)
            estimated_seconds = estimate.get("estimated_seconds")
            started_at = time.time()
            total_paths = len(polylines)
            wide.set(
                copies=copies,
                paths=total_paths,
                shapes=total_shapes,
                segments=total,
                est_seconds=estimated_seconds,
            )
            start_copy = max(
                0,
                min(copies, int(job.get("next_copy", 0) or 0)),
            )
            start_path = max(0, int(job.get("next_path", 0) or 0))
            if total_paths and start_path >= total_paths:
                start_copy = min(
                    copies,
                    start_copy + start_path // total_paths,
                )
                start_path %= total_paths
            if start_copy >= copies:
                start_path = 0
            done_shapes = min(
                total_shapes,
                start_copy * total_paths + start_path,
            )
            done = min(
                total,
                start_copy * total_per_copy + prefix_segments[start_path],
            )

            deps.checkpoint(
                job,
                status="running",
                copies=copies,
                total_paths=total_paths,
                total_shapes=total_shapes,
                total_segments=total,
                next_copy=start_copy,
                next_path=start_path,
                completed_shapes=done_shapes,
                completed_segments=done,
            )

            deps.emit(
                "state",
                state="plotting",
                total=total,
                done=done,
                shapes_total=total_shapes,
                shapes_done=done_shapes,
                estimated_seconds=estimated_seconds,
            )
            deps.emit(
                "progress",
                phase="plotting",
                **progress_payload(
                    done,
                    total,
                    done_shapes,
                    total_shapes,
                    started_at,
                    estimated_seconds=estimated_seconds,
                ),
            )
            if done_shapes:
                deps.emit(
                    "log",
                    msg=(
                        f"Resuming at copy {start_copy + 1}, "
                        f"path {start_path + 1}."
                    ),
                )
            deps.emit(
                "log",
                msg=(
                    f"Plotting {len(polylines)} paths, "
                    f"{total_per_copy} segments per copy…"
                ),
            )

            for copy_i in range(start_copy, copies):
                self._check_stopped()
                path_start = start_path if copy_i == start_copy else 0
                if copy_i > 0 and path_start == 0:
                    delay = settings.get("page_delay", 15)
                    deps.emit(
                        "log",
                        msg=f"Waiting {delay}s before copy {copy_i + 1}…",
                    )
                    for _ in range(delay * 10):
                        self._check_stopped()
                        time.sleep(0.1)

                for path_i, polyline in enumerate(
                    polylines[path_start:],
                    start=path_start,
                ):
                    self._check_stopped()
                    plotter.move(polyline[0][0], polyline[0][1])
                    plotter.pen_down()
                    arc = getattr(polyline, "arc", None)
                    if arc is not None:
                        plotter.arc(arc["cx"], arc["cy"], arc["r"])
                        done += max(0, len(polyline) - 1)
                        self._emit_progress(
                            done,
                            total,
                            done_shapes,
                            total_shapes,
                            started_at,
                            estimated_seconds,
                        )
                    else:
                        for point in polyline[1:]:
                            self._check_stopped()
                            plotter.draw(point[0], point[1])
                            done += 1
                            if done % 25 == 0:
                                self._emit_progress(
                                    done,
                                    total,
                                    done_shapes,
                                    total_shapes,
                                    started_at,
                                    estimated_seconds,
                                )
                    plotter.pen_up()
                    next_copy = copy_i
                    next_path = path_i + 1
                    if next_path >= total_paths:
                        next_copy += 1
                        next_path = 0
                    done_shapes = min(
                        total_shapes,
                        next_copy * total_paths + next_path,
                    )
                    done = min(
                        total,
                        next_copy * total_per_copy
                        + prefix_segments[next_path],
                    )
                    deps.checkpoint(
                        job,
                        status="running",
                        next_copy=next_copy,
                        next_path=next_path,
                        completed_shapes=done_shapes,
                        completed_segments=done,
                    )
                    self._emit_progress(
                        done,
                        total,
                        done_shapes,
                        total_shapes,
                        started_at,
                        estimated_seconds,
                    )

            plotter.pen_up()
            deps.emit("log", msg="Returning home…")
            plotter.move(0, 0)
            deps.checkpoint(
                job,
                status="done",
                next_copy=copies,
                next_path=0,
                completed_shapes=total_shapes,
                completed_segments=total,
            )
            deps.emit("state", state="done")
            self._emit_progress(
                total,
                total,
                total_shapes,
                total_shapes,
                started_at,
                estimated_seconds,
            )
            deps.emit("log", msg="Done!")
            wide.emit("success", done_segments=total)

        except Exception as exc:
            self._handle_failure(job, wide, exc, done)
        finally:
            if plotter:
                plotter.close()

    def wait_for_pen_change(
        self,
        part,
        pen_i,
        pen_total,
        copy_i,
        copies,
        reason,
    ):
        deps = self.deps
        deps.pen_change_event.clear()
        deps.emit(
            "state",
            state="pen_change",
            name=part["name"],
            colour=part["colour"],
            pen_index=pen_i,
            pen_total=pen_total,
            copy_index=copy_i,
            copies=copies,
            reason=reason,
        )
        suffix = (
            f", new sheet for copy {copy_i + 1}"
            if reason == "new_sheet"
            else ""
        )
        deps.emit(
            "log",
            msg=(
                f"Load pen {part['name']} "
                f"(pen {pen_i + 1} of {pen_total}){suffix}…"
            ),
        )
        while not deps.pen_change_event.is_set():
            self._check_stopped()
            deps.pen_change_event.wait(0.1)

    def run_multipen(self, job, request_id=None):
        deps = self.deps
        plotter = None
        done = 0
        wide = deps.wide_event("worker.plot", request_id)
        resumed = bool(
            job.get("next_path")
            or job.get("next_pen")
            or job.get("next_copy")
        )
        wide.set(resumed=resumed, multipen=True)
        try:
            svg_bytes = deps.job_svg_bytes(job)
            settings = job.get("settings") or deps.default_settings()
            placement = job.get("placement") or {"x": 0.0, "y": 0.0}
            wide.set(port=settings.get("port"))
            deps.checkpoint(job, status="running")

            deps.emit("state", state="parsing")
            deps.emit("log", msg="Parsing SVG per pen…")
            order = [
                (pen["name"], pen.get("colour", "#000000"))
                for pen in job["pens"]
            ]
            parts = deps.split_svg_pens(svg_bytes, order)
            if len(parts) <= 1:
                job.pop("pens", None)
                return self.run(job, request_id)

            pen_total = len(parts)
            pen_polys = []
            for part in parts:
                self._check_stopped()
                pen_polys.append(
                    deps.placed_polylines(
                        part["svg"].encode("utf-8"),
                        settings,
                        placement=placement,
                    )
                )
            pen_segments = [
                sum(max(0, len(polyline) - 1) for polyline in polylines)
                for polylines in pen_polys
            ]
            pen_paths = [len(polylines) for polylines in pen_polys]

            copies = max(1, int(settings.get("copies", 1) or 1))
            per_copy_paths = sum(pen_paths)
            per_copy_segments = sum(pen_segments)
            total_paths = per_copy_paths * copies
            total = per_copy_segments * copies
            total_shapes = total_paths

            all_polylines = [
                polyline
                for polylines in pen_polys
                for polyline in polylines
            ]
            if not all_polylines:
                deps.checkpoint(
                    job,
                    status="error",
                    error="No paths found in SVG.",
                )
                deps.emit("state", state="error")
                deps.emit("error", msg="No paths found in SVG.")
                wide.emit(
                    "error",
                    level=logging.ERROR,
                    error="No paths found in SVG.",
                )
                return
            estimated_seconds = deps.estimate_polylines(
                all_polylines,
                settings,
            ).get("estimated_seconds")

            def completed_at(copy_i, pen_i, path_i):
                shapes = (
                    copy_i * per_copy_paths
                    + sum(pen_paths[:pen_i])
                    + path_i
                )
                segments = (
                    copy_i * per_copy_segments
                    + sum(pen_segments[:pen_i])
                    + sum(
                        max(0, len(polyline) - 1)
                        for polyline in pen_polys[pen_i][:path_i]
                    )
                )
                return (
                    min(total_shapes, shapes),
                    min(total, segments),
                )

            start_copy = max(
                0,
                min(copies, int(job.get("next_copy", 0) or 0)),
            )
            start_pen = max(
                0,
                min(pen_total - 1, int(job.get("next_pen", 0) or 0)),
            )
            start_path = max(0, int(job.get("next_path", 0) or 0))
            if start_copy >= copies:
                start_pen, start_path = 0, 0
                done_shapes, done = total_shapes, total
            else:
                done_shapes, done = completed_at(
                    start_copy,
                    start_pen,
                    start_path,
                )

            started_at = time.time()
            wide.set(
                copies=copies,
                paths=total_paths,
                shapes=total_shapes,
                segments=total,
                est_seconds=estimated_seconds,
                pens=pen_total,
            )
            deps.checkpoint(
                job,
                status="running",
                copies=copies,
                total_paths=total_paths,
                total_shapes=total_shapes,
                total_segments=total,
                next_copy=start_copy,
                next_pen=start_pen,
                next_path=start_path,
                completed_shapes=done_shapes,
                completed_segments=done,
            )

            deps.emit(
                "state",
                state="plotting",
                total=total,
                done=done,
                shapes_total=total_shapes,
                shapes_done=done_shapes,
                estimated_seconds=estimated_seconds,
            )
            self._emit_progress(
                done,
                total,
                done_shapes,
                total_shapes,
                started_at,
                estimated_seconds,
            )
            deps.emit(
                "log",
                msg=f"Plotting {pen_total} pens, {total_paths} paths…",
            )

            plotter = deps.open_plotter(settings["port"], settings)
            first_action = True
            for copy_i in range(start_copy, copies):
                self._check_stopped()
                pen_start = start_pen if copy_i == start_copy else 0
                for pen_i in range(pen_start, pen_total):
                    self._check_stopped()
                    path_start = (
                        start_path
                        if copy_i == start_copy and pen_i == pen_start
                        else 0
                    )
                    # A fresh job can start with its loaded pen. A resume cannot
                    # know which pen is mounted, so it always asks first.
                    if not (first_action and not resumed):
                        reason = (
                            "new_sheet"
                            if pen_i == 0 and copy_i > 0
                            else "swap"
                        )
                        deps.wait_pen_change(
                            parts[pen_i],
                            pen_i,
                            pen_total,
                            copy_i,
                            copies,
                            reason,
                        )
                    first_action = False

                    deps.emit("state", state="homing")
                    deps.emit(
                        "log",
                        msg=f"Homing for pen {parts[pen_i]['name']}…",
                    )
                    plotter.home()
                    plotter.init()
                    plotter.pen_up()
                    deps.emit("state", state="plotting")

                    polylines = pen_polys[pen_i]
                    for path_i in range(path_start, len(polylines)):
                        self._check_stopped()
                        polyline = polylines[path_i]
                        plotter.move(polyline[0][0], polyline[0][1])
                        plotter.pen_down()
                        arc = getattr(polyline, "arc", None)
                        if arc is not None:
                            plotter.arc(arc["cx"], arc["cy"], arc["r"])
                            done += max(0, len(polyline) - 1)
                            self._emit_progress(
                                done,
                                total,
                                done_shapes,
                                total_shapes,
                                started_at,
                                estimated_seconds,
                            )
                        else:
                            for point in polyline[1:]:
                                self._check_stopped()
                                plotter.draw(point[0], point[1])
                                done += 1
                                if done % 25 == 0:
                                    self._emit_progress(
                                        done,
                                        total,
                                        done_shapes,
                                        total_shapes,
                                        started_at,
                                        estimated_seconds,
                                    )
                        plotter.pen_up()
                        next_copy = copy_i
                        next_pen = pen_i
                        next_path = path_i + 1
                        if next_path >= pen_paths[pen_i]:
                            next_path, next_pen = 0, pen_i + 1
                            if next_pen >= pen_total:
                                next_pen, next_copy = 0, copy_i + 1
                        done_shapes, done = completed_at(
                            next_copy,
                            next_pen,
                            next_path,
                        )
                        deps.checkpoint(
                            job,
                            status="running",
                            next_copy=next_copy,
                            next_pen=next_pen,
                            next_path=next_path,
                            completed_shapes=done_shapes,
                            completed_segments=done,
                        )
                        self._emit_progress(
                            done,
                            total,
                            done_shapes,
                            total_shapes,
                            started_at,
                            estimated_seconds,
                        )

            plotter.pen_up()
            deps.emit("log", msg="Returning home…")
            plotter.move(0, 0)
            deps.checkpoint(
                job,
                status="done",
                next_copy=copies,
                next_pen=0,
                next_path=0,
                completed_shapes=total_shapes,
                completed_segments=total,
            )
            deps.emit("state", state="done")
            self._emit_progress(
                total,
                total,
                total_shapes,
                total_shapes,
                started_at,
                estimated_seconds,
            )
            deps.emit("log", msg="Done!")
            wide.emit("success", done_segments=total)

        except Exception as exc:
            self._handle_failure(job, wide, exc, done)
        finally:
            if plotter:
                plotter.close()

    def _check_stopped(self):
        if self.deps.stop_event.is_set():
            raise RuntimeError("__stopped__")

    def _emit_progress(
        self,
        done,
        total,
        done_shapes,
        total_shapes,
        started_at,
        estimated_seconds,
    ):
        self.deps.emit(
            "progress",
            phase="plotting",
            **progress_payload(
                done,
                total,
                done_shapes,
                total_shapes,
                started_at,
                estimated_seconds=estimated_seconds,
            ),
        )

    def _handle_failure(self, job, wide, exc, done):
        deps = self.deps
        if deps.stop_event.is_set() or "__stopped__" in str(exc):
            if job:
                deps.checkpoint(job, status="stopped")
            deps.emit("state", state="idle")
            deps.emit("log", msg="Stopped.")
            wide.emit("stopped", done_segments=done)
        else:
            if job:
                deps.checkpoint(job, status="error", error=str(exc))
            deps.emit("state", state="error")
            deps.emit("error", msg=str(exc))
            wide.emit(
                "error",
                level=logging.ERROR,
                error=str(exc),
                done_segments=done,
            )
