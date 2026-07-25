"""Durable resumable plot jobs.

The web layer decides when a plot starts or resumes; workers advance the
checkpoint. This module owns the serialized job shape and its public
projection so both callers share one lifecycle model.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


Job = dict[str, Any]


@dataclass(frozen=True)
class PlotJobStore:
    """Persist and project the single resumable job for a plotter instance."""

    path: Callable[[], Path]
    split_svg_pens: Callable[[bytes], list[dict]]
    thread_alive: Callable[[], bool]

    @staticmethod
    def now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def svg_bytes(job: Job) -> bytes:
        return base64.b64decode(job.get("svg_b64", "").encode("ascii"))

    def save(self, job: Job) -> Job:
        job["updated_at"] = self.now_ms()
        path = self.path()
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
        # Windows can transiently hold the target through antivirus/indexing.
        # Retry briefly so a momentary reader cannot abort a physical plot.
        for attempt in range(10):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.02)
        return job

    def load(self) -> Job | None:
        path = self.path()
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None

    def delete(self) -> None:
        try:
            self.path().unlink()
        except FileNotFoundError:
            pass

    def create(
        self,
        svg_bytes: bytes,
        settings: dict,
        placement: dict,
    ) -> Job:
        now = self.now_ms()
        copies = max(1, int((settings or {}).get("copies", 1) or 1))
        split = self.split_svg_pens(svg_bytes)
        job = {
            "id": uuid.uuid4().hex,
            "created_at": now,
            "updated_at": now,
            "status": "queued",
            "svg_b64": base64.b64encode(svg_bytes).decode("ascii"),
            "settings": dict(settings or {}),
            "placement": {
                "x": float((placement or {}).get("x", 0)),
                "y": float((placement or {}).get("y", 0)),
            },
            "copies": copies,
            "total_paths": 0,
            "total_shapes": 0,
            "total_segments": 0,
            "next_copy": 0,
            "next_pen": 0,
            "next_path": 0,
            "completed_shapes": 0,
            "completed_segments": 0,
        }
        if len(split) > 1:
            # Freeze order and metadata so a resumed job is independent of
            # later drawing-set edits.
            job["pens"] = [
                {
                    "name": part["name"],
                    "colour": part["colour"],
                    "shapes": part["shapes"],
                }
                for part in split
            ]
        return self.save(job)

    def checkpoint(self, job: Job, **updates: Any) -> Job:
        job.update(updates)
        return self.save(job)

    def normalise(self, job: Job | None) -> Job | None:
        if not job:
            return None
        if job.get("status") == "running" and not self.thread_alive():
            job["status"] = "crashed"
            self.save(job)
        return job

    def public(self, job: Job | None) -> dict[str, Any]:
        job = self.normalise(job)
        if not job:
            return {"exists": False, "resumable": False}

        total_shapes = max(0, int(job.get("total_shapes", 0) or 0))
        total_segments = max(0, int(job.get("total_segments", 0) or 0))
        completed_shapes = min(
            total_shapes,
            max(0, int(job.get("completed_shapes", 0) or 0)),
        )
        completed_segments = min(
            total_segments,
            max(0, int(job.get("completed_segments", 0) or 0)),
        )
        status = job.get("status", "unknown")
        resumable = status in {
            "queued",
            "running",
            "stopped",
            "error",
            "crashed",
        } and (total_shapes == 0 or completed_shapes < total_shapes)
        return {
            "exists": True,
            "id": job.get("id"),
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
            "status": status,
            "resumable": resumable,
            "copies": int(job.get("copies", 1) or 1),
            "next_copy": int(job.get("next_copy", 0) or 0),
            "next_pen": int(job.get("next_pen", 0) or 0),
            "next_path": int(job.get("next_path", 0) or 0),
            "pens": job.get("pens") or None,
            "total_paths": int(job.get("total_paths", 0) or 0),
            "total_shapes": total_shapes,
            "total_segments": total_segments,
            "completed_shapes": completed_shapes,
            "completed_segments": completed_segments,
            "shapes_remaining": max(0, total_shapes - completed_shapes),
            "segments_remaining": max(
                0,
                total_segments - completed_segments,
            ),
            "progress_fraction": round(
                (
                    completed_segments / total_segments
                    if total_segments
                    else 0.0
                ),
                4,
            ),
        }
