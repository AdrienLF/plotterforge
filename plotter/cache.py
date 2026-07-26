"""On-disk cache of parsed, placed polylines.

Flattening curves and reordering paths is the slow part of a plot, so the
placed result is cached keyed by everything that changes it: the SVG bytes,
the curve resolution, the reordering mode, the merge tolerance and the
placement offset. Resuming or re-plotting the same drawing then skips
re-parsing entirely.

This used to be a pickle. Two problems with that. `pickle.load` executes
whatever the file says, and this is the one workspace artefact that is written
silently, never reviewed, and safe to throw away — so anything that could drop
a file into the state directory got code execution on the next resume. And the
payload embedded the `ArcPath` class path, so moving that class between modules
(which the decomposition did) silently invalidated or broke every cache file.

The format here reads only a JSON header and a block of float64s, so a corrupt,
stale or hostile file can do nothing worse than miss. Layout:

    b"PFPATHS1" | uint64 header length | header JSON | float64 coordinates

The header carries the signature and, per path, its point count and optional
arc metadata. Coordinates are stored little-endian and interleaved x, y.
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
from array import array
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotter.paths import ArcPath, _reordering_mode

MAGIC = b"PFPATHS1"
_HEADER_LEN = struct.Struct("<Q")
_LITTLE = sys.byteorder == "little"

Polyline = Sequence[tuple[float, float]]


def signature(svg_bytes: bytes, settings: dict | None,
              placement: dict | None) -> str:
    """Hash everything that changes the placed polylines for this drawing."""
    meta = {
        "curve_step_mm": float((settings or {}).get("curve_step_mm", 0.5) or 0.5),
        "reordering": _reordering_mode(settings),
        "merge_tol": round(float((settings or {}).get("merge_tolerance_mm", 0) or 0), 4),
        "px": round(float((placement or {}).get("x", 0.0)), 4),
        "py": round(float((placement or {}).get("y", 0.0)), 4),
    }
    h = hashlib.sha256()
    h.update(svg_bytes)
    h.update(json.dumps(meta, sort_keys=True).encode())
    return h.hexdigest()


def _arc_of(poly: Polyline) -> dict | None:
    arc = getattr(poly, "arc", None)
    if not arc:
        return None
    try:
        return {"cx": float(arc["cx"]), "cy": float(arc["cy"]), "r": float(arc["r"])}
    except (KeyError, TypeError, ValueError):
        return None


def encode(sig: str, polylines: Iterable[Polyline]) -> bytes:
    """Serialize placed polylines. Arc tags survive; nothing else is stored."""
    coords = array("d")
    paths: list[dict[str, Any]] = []
    for poly in polylines:
        points = list(poly)
        coords.extend(float(c) for point in points for c in point[:2])
        paths.append({"n": len(points), "arc": _arc_of(poly)})
    header = json.dumps({"sig": sig, "paths": paths},
                        separators=(",", ":")).encode("utf-8")
    if not _LITTLE:
        coords.byteswap()
    return MAGIC + _HEADER_LEN.pack(len(header)) + header + coords.tobytes()


def decode(blob: bytes, sig: str | None = None) -> list[Polyline] | None:
    """Inverse of `encode`, or None if `blob` is not a cache for `sig`.

    Every malformed input returns None rather than raising: a cache miss is
    always a correct answer here, and the caller has no better recovery.
    """
    try:
        if not blob.startswith(MAGIC):
            return None
        start = len(MAGIC) + _HEADER_LEN.size
        (header_len,) = _HEADER_LEN.unpack_from(blob, len(MAGIC))
        header = json.loads(blob[start:start + header_len])
        if sig is not None and header.get("sig") != sig:
            return None
        paths = header["paths"]
        counts = [int(entry["n"]) for entry in paths]
        coords = array("d")
        coords.frombytes(blob[start + header_len:])
        if not _LITTLE:
            coords.byteswap()
    except (KeyError, TypeError, ValueError, struct.error,
            UnicodeDecodeError, json.JSONDecodeError):
        return None
    if len(coords) != 2 * sum(counts):
        return None  # truncated or padded — the point counts must tile exactly

    out: list[Polyline] = []
    at = 0
    for entry, count in zip(paths, counts):
        points = [(coords[i], coords[i + 1]) for i in range(at, at + 2 * count, 2)]
        at += 2 * count
        arc = entry.get("arc")
        if arc:
            tagged = ArcPath(points)
            tagged.arc = arc
            out.append(tagged)
        else:
            out.append(points)
    return out


@dataclass(frozen=True)
class PathsCache:
    """A single-entry cache file: the last drawing plotted, and only that one.

    One entry is deliberate. The cache exists so that resuming or re-plotting
    the drawing you are working on is instant; keeping a history of drawings
    you have moved on from would grow without bound in the workspace for no
    benefit the user would notice.

    `path` is a callable so tests (and anything that relocates the workspace)
    can repoint the file between calls rather than at construction.
    """

    path: Callable[[], Path]

    def load(self, sig: str) -> list[Polyline] | None:
        try:
            blob = self.path().read_bytes()
        except OSError:
            return None
        return decode(blob, sig)

    def store(self, sig: str, polylines: Iterable[Polyline]) -> None:
        """Best-effort write. A cache that cannot be written must not fail a
        plot, so every filesystem error here is swallowed."""
        path = self.path()
        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            tmp.write_bytes(encode(sig, polylines))
            tmp.replace(path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
