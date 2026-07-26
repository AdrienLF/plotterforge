"""Project model + on-disk workspace.

A project bundles the source image, the current Drawing Area, Drawing Set, the
selected PFM + params, and an ordered list of saved Versions. Everything lives
under ``~/.plotterforge/projects/<id>/``.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from .composition import Composition
from .canvas import DrawingArea
from .pens import DrawingSet
from .regions import Region, apply_mask_to_alpha
from .versioning import Version

WORKSPACE = Path.home() / ".plotterforge"
_LEGACY_WORKSPACE = Path.home() / ".plotter_studio"
PROJECTS_DIR = WORKSPACE / "projects"

# Stamped into every project.json so a future format change can migrate rather
# than guess. Projects written before this existed have no key and read as 0.
#   1 — page size unified: Composition.page is derived from DrawingArea, not an
#       independent (and never-written) A3 constant.
#   2 — layer SVGs use content-addressed paths so the manifest and its assets
#       can be committed without invalidating the previous project snapshot.
#   3 — raster bytes are unique, layer-owned assets; the analysis source is a
#       layer id rather than a second project-global copy of the imported file.
SCHEMA_VERSION = 3

_LOG = logging.getLogger(__name__)


def _atomic_write_text(target: Path, text: str) -> None:
    """Write UTF-8 text through a unique sibling and atomically replace target."""
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(target)
    finally:
        # On a Python exception we can clean up. A process crash may leave this
        # harmless orphan behind; the next successful layer save removes it.
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _migrate_legacy_workspace() -> None:
    # One-time move of pre-rename data (~/.plotter_studio) to the new location.
    if _LEGACY_WORKSPACE.is_dir() and not WORKSPACE.exists():
        try:
            _LEGACY_WORKSPACE.rename(WORKSPACE)
        except OSError:
            pass  # e.g. cross-device or permission issue; fall back to a fresh workspace


_migrate_legacy_workspace()


class VersionSnapshotError(ValueError):
    pass


class Project:
    def __init__(self, pid: str):
        self.id = pid
        self.dir = PROJECTS_DIR / pid
        self.name = "Untitled"
        self.image_name = ""
        self.source_layer_id: str | None = None
        self.area = DrawingArea()
        self.drawing_set = DrawingSet()
        self.composition = Composition()
        self.regions: list[Region] = []
        self.selected_region_id: str | None = None
        self.field_masks: list[dict] = []   # painted grayscale field masks
        self.pfm_id = "voronoi_stippling"
        self.params: dict[str, Any] = {}
        self.versions: list[Version] = []
        # Flask serves requests concurrently. This protects the on-disk commit
        # sequence (including nested save() from save_composition_layers()) from
        # two requests reusing the same temporary manifest or interleaving GC.
        self._save_lock = threading.RLock()

    # ── paths ────────────────────────────────────────────────────────────────
    @property
    def versions_dir(self) -> Path:
        return self.dir / "versions"

    @property
    def layers_dir(self) -> Path:
        return self.dir / "layers"

    @property
    def regions_dir(self) -> Path:
        return self.dir / "regions"

    @property
    def thumb_dir(self) -> Path:
        # Cached page previews for the project browser. Derived, disposable and
        # unreferenced by the manifest: deleting it costs a re-render, nothing
        # more. Created on first write rather than in ensure_dirs, so projects
        # nobody has browsed stay free of it.
        return self.dir / "thumb"

    @property
    def image_path(self) -> Path | None:
        layer = self.source_layer()
        return self.dir / layer.image_path if layer and layer.image_path else None

    def source_layer(self):
        if not self.source_layer_id:
            return None
        return next(
            (layer for layer in self.composition.layers
             if layer.id == self.source_layer_id),
            None,
        )

    # ── persistence ──────────────────────────────────────────────────────────
    def ensure_dirs(self) -> None:
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        self.layers_dir.mkdir(parents=True, exist_ok=True)
        self.regions_dir.mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "name": self.name,
            "image_name": self.image_name,
            "source_layer_id": self.source_layer_id,
            "area": self.area.to_dict(),
            "drawing_set": self.drawing_set.to_dict(),
            "composition": self.composition.to_dict(),
            "regions": [r.to_dict() for r in self.regions],
            "selected_region_id": self.selected_region_id,
            "field_masks": self.field_masks,
            "pfm_id": self.pfm_id,
            "params": self.params,
            "versions": [v.to_dict() for v in self.versions],
        }

    def save(self) -> None:
        """Persist the manifest atomically.

        This used to be a bare ``write_text``, so a crash (or a full disk) part
        way through left a truncated ``project.json`` and lost the whole project
        — layers, versions, regions and all. Writing to a sibling temp file and
        renaming means a reader ever sees either the old manifest or the new one.
        ``Path.replace`` is atomic within a filesystem, and the temp file is a
        sibling so it always is one.
        """
        with self._save_lock:
            self.ensure_dirs()
            target = self.dir / "project.json"
            _atomic_write_text(target, json.dumps(self.to_dict(), indent=2))

    # ── page size ────────────────────────────────────────────────────────────
    def sync_page_from_area(self) -> None:
        """Derive ``composition.page`` from the drawing area.

        ``DrawingArea`` is the single source of truth for page size: it is what
        the user edits in the Drawing Area panel, and what drives generation
        sizing via ``working_resolution``. ``Composition.page`` is a derived
        cache that the composition renderer, the exporter and the viewport read.

        Before this existed, nothing in the codebase ever wrote
        ``Composition.page`` — it stayed at its A3 default from birth. So
        choosing A4 resampled the drawing for A4 while the visible page and the
        exported SVG stayed A3. Keeping it derived is what makes the two agree.

        ``page_size_mm`` already applies the unit factor and the portrait/
        landscape swap, so the stored page is always plain millimetres.
        """
        w, h = self.area.page_size_mm()
        self.composition.page = {
            "width": round(float(w), 4),
            "height": round(float(h), 4),
            "units": "mm",
        }

    @classmethod
    def load(cls, pid: str) -> "Project":
        p = cls(pid)
        f = p.dir / "project.json"
        if f.exists():
            d = json.loads(f.read_text())
            p.name = d.get("name", "Untitled")
            p.image_name = d.get("image_name", "")
            p.source_layer_id = d.get("source_layer_id") or None
            legacy_image_path = p.dir / p.image_name if p.image_name else None
            p.area = DrawingArea.from_dict(d.get("area"))
            p.drawing_set = DrawingSet.from_dict(d.get("drawing_set"))
            p.composition = Composition.from_dict(d.get("composition"))
            p.regions = [Region.from_dict(r) for r in d.get("regions", [])]
            p.selected_region_id = d.get("selected_region_id")
            if p.selected_region_id and not p.get_region(p.selected_region_id):
                p.selected_region_id = None
            p.field_masks = [dict(m) for m in d.get("field_masks", [])]
            for layer in p.composition.layers:
                layer_path = p.dir / layer.svg_path if layer.svg_path else None
                if layer_path and layer_path.exists():
                    layer.svg = layer_path.read_text()
            p.pfm_id = d.get("pfm_id", "voronoi_stippling")
            p.params = d.get("params", {})
            p.versions = [Version.from_dict(v) for v in d.get("versions", [])]
            schema_version = int(d.get("schema_version", 0) or 0)
            if schema_version < 3:
                p._migrate_raster_ownership(legacy_image_path)
            else:
                before = json.dumps(p.to_dict(), sort_keys=True)
                p._enforce_raster_ownership()
                p._reconcile_source_state()
                if json.dumps(p.to_dict(), sort_keys=True) != before:
                    p.save_composition_layers()
        # Migration (schema_version 0 -> 1). Older manifests carry a page that
        # was never written and is therefore still A3, even when the drawing
        # area says otherwise. The drawing area wins: it is what the panel has
        # been showing the user all along.
        p.sync_page_from_area()
        return p

    def save_composition_layers(self) -> None:
        """Atomically commit the manifest and the layer SVGs it references.

        Layer bodies are content-addressed. A changed layer is written under a
        new name while the currently committed manifest and all of its files
        remain untouched. Only after every new asset exists do we atomically
        replace ``project.json``; obsolete files are garbage-collected last.

        The previous implementation deleted old files before saving the new
        manifest. A crash in that window left the old manifest pointing at
        missing layers, which the loader then rendered as empty artwork.
        """
        with self._save_lock:
            self.ensure_dirs()
            self._enforce_raster_ownership()
            self._reconcile_source_state()
            previous_paths = {
                layer.id: layer.svg_path for layer in self.composition.layers
            }
            try:
                for layer in self.composition.layers:
                    digest = hashlib.sha256(layer.svg.encode("utf-8")).hexdigest()
                    layer.svg_path = f"layers/{layer.id}-{digest}.svg"
                    target = self.dir / layer.svg_path
                    if not target.exists():
                        _atomic_write_text(target, layer.svg)

                # Commit point. Before this succeeds, the previous manifest and
                # every asset it references are still present.
                self.save()
            except BaseException:
                # Keep the in-memory model aligned with the still-committed
                # manifest. Any staged content-addressed files are harmless and
                # will be collected after a later successful save.
                for layer in self.composition.layers:
                    if layer.id in previous_paths:
                        layer.svg_path = previous_paths[layer.id]
                raise

            # Post-commit GC: a failure here wastes disk space but cannot damage
            # the newly committed project.
            referenced = {
                Path(rel).name
                for layer in self.composition.layers
                for rel in (layer.svg_path, getattr(layer, "image_path", ""))
                if rel
            }
            for path in self.layers_dir.iterdir():
                if path.is_file() and path.name not in referenced:
                    try:
                        path.unlink()
                    except OSError as exc:
                        _LOG.warning("could not remove obsolete layer asset %s: %s", path, exc)

    # ── raster ownership invariants ─────────────────────────────────────────
    @staticmethod
    def _image_layer(layer) -> bool:
        return layer.kind in ("raster", "pathfinding")

    def _canonical_layer_image_path(self, layer, source: Path) -> tuple[str, Path]:
        suffix = source.suffix.lower() or ".png"
        rel = f"layers/{layer.id}{suffix}"
        return rel, self.dir / rel

    def _enforce_raster_ownership(self) -> None:
        """Make every image-backed layer own one unique file.

        Imported SVG, generator and Cavalry layers are vector-only. Image
        layers are canonicalised to ``layers/<layer-id>.<ext>`` so duplicate,
        version and legacy manifests cannot quietly share one mutable raster.
        """
        self.ensure_dirs()
        for layer in self.composition.layers:
            if not self._image_layer(layer):
                layer.image_path = ""
                layer.region_id = None
                continue
            if not layer.image_path:
                continue
            source = self.dir / layer.image_path
            if not source.exists():
                layer.image_path = ""
                continue
            rel, target = self._canonical_layer_image_path(layer, source)
            if source != target:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            layer.image_path = rel

    def _reconcile_source_state(self) -> None:
        layer = self.source_layer()
        path = self.dir / layer.image_path if layer and layer.image_path else None
        if layer and self._image_layer(layer) and path and path.exists():
            return
        old_id = self.source_layer_id
        if old_id:
            self._clear_source_derivatives({old_id})
        self.source_layer_id = None
        self.image_name = ""

    def _migrate_raster_ownership(self, legacy_image_path: Path | None) -> None:
        """Convert the pre-v3 project-global source into independent layer files."""
        self.ensure_dirs()
        legacy_exists = bool(legacy_image_path and legacy_image_path.exists())
        for layer in self.composition.layers:
            if not self._image_layer(layer):
                layer.image_path = ""
                continue
            current = self.dir / layer.image_path if layer.image_path else None
            generated_pathfinding = (
                layer.kind == "pathfinding"
                and bool((layer.source or {}).get("pfm_id"))
            )
            if (
                (not current or not current.exists())
                and legacy_exists
                and (layer.kind == "raster" or generated_pathfinding)
            ):
                rel, target = self._canonical_layer_image_path(
                    layer, legacy_image_path)
                shutil.copy2(legacy_image_path, target)
                layer.image_path = rel

        candidates = [
            layer for layer in self.composition.layers
            if layer.kind == "raster" and layer.image_path
            and (self.dir / layer.image_path).exists()
        ]
        if not self.source_layer_id and candidates:
            self.source_layer_id = candidates[-1].id
        source = self.source_layer()
        if source:
            self.image_name = str(
                source.source.get("filename") or self.image_name or source.name)
        for region in self.regions:
            if not region.source_layer_id:
                region.source_layer_id = self.source_layer_id or ""
        for mask in self.field_masks:
            mask.setdefault("source_layer_id", self.source_layer_id or "")

        self.save_composition_layers()
        if legacy_exists and legacy_image_path != self.image_path:
            try:
                legacy_image_path.unlink()
            except OSError:
                pass

    @staticmethod
    def _without_field_mask_refs(params: dict, removed_ids: set[str]) -> dict:
        params = dict(params or {})
        bindings = dict(params.get("field_bindings") or {})
        cleaned = {}
        for name, binding in bindings.items():
            binding = dict(binding or {})
            rows = [
                dict(row) for row in binding.get("layers") or []
                if not (
                    row.get("type") == "paint"
                    and str(row.get("paint_id") or "") in removed_ids
                )
            ]
            if rows:
                binding["layers"] = rows
                cleaned[name] = binding
        if cleaned:
            params["field_bindings"] = cleaned
        else:
            params.pop("field_bindings", None)
        return params

    def _scrub_layer_references(
        self,
        region_ids: set[str],
        field_ids: set[str],
        source_layer_ids: set[str],
    ) -> None:
        for layer in self.composition.layers:
            changed = False
            if layer.region_id in region_ids:
                layer.region_id = None
                layer.occlusion_mask = None
                changed = True
            source = dict(layer.source or {})
            if source.get("region_id") in region_ids:
                source.pop("region_id", None)
                source.pop("region_name", None)
                changed = True
            if source.get("raster_source_layer_id") in source_layer_ids:
                source.pop("raster_source_layer_id", None)
                changed = True
            if field_ids and source.get("params"):
                source["params"] = self._without_field_mask_refs(
                    source["params"], field_ids)
                changed = True
            layer.source = source

            style = dict(layer.pathfinding_style or {})
            if field_ids and style.get("params"):
                style["params"] = self._without_field_mask_refs(
                    style["params"], field_ids)
                changed = True
            cache = dict(style.get("cache") or {})
            if cache.get("region_id") in region_ids:
                cache.pop("region_id", None)
                style["cache"] = cache
                changed = True
            if changed and style:
                style["status"] = "stale"
                style["error"] = ""
                layer.pathfinding_style = style
        if field_ids:
            self.params = self._without_field_mask_refs(self.params, field_ids)

    def _clear_source_derivatives(
        self, source_layer_ids: set[str] | None = None
    ) -> None:
        source_layer_ids = set(source_layer_ids or [])
        remove_all = not source_layer_ids
        include_unowned = bool(
            self.source_layer_id
            and self.source_layer_id in source_layer_ids
        )
        removed_regions = [
            region for region in self.regions
            if remove_all or (include_unowned and not region.source_layer_id)
            or region.source_layer_id in source_layer_ids
        ]
        removed_fields = [
            mask for mask in self.field_masks
            if remove_all or (include_unowned and not mask.get("source_layer_id"))
            or mask.get("source_layer_id") in source_layer_ids
        ]
        region_ids = {region.id for region in removed_regions}
        field_ids = {str(mask.get("id")) for mask in removed_fields}
        for region in removed_regions:
            for rel in (region.mask_path, region.preview_path):
                if rel:
                    try:
                        (self.dir / rel).unlink()
                    except FileNotFoundError:
                        pass
        for mask in removed_fields:
            if mask.get("path"):
                try:
                    (self.dir / mask["path"]).unlink()
                except FileNotFoundError:
                    pass
        self.regions = [r for r in self.regions if r.id not in region_ids]
        self.field_masks = [
            m for m in self.field_masks if str(m.get("id")) not in field_ids
        ]
        if self.selected_region_id in region_ids:
            self.selected_region_id = None
        self._scrub_layer_references(
            region_ids, field_ids, source_layer_ids)

    def activate_source_layer(self, layer, filename: str) -> None:
        if not self._image_layer(layer) or not layer.image_path:
            raise ValueError("Source layer has no raster")
        previous = self.source_layer_id
        if previous:
            self._clear_source_derivatives({previous})
        self.source_layer_id = layer.id
        self.image_name = str(filename or layer.name)

    def delete_composition_layer(self, layer_id: str) -> bool:
        layer = next(
            (item for item in self.composition.layers if item.id == layer_id),
            None,
        )
        if layer is None:
            return False
        self._clear_source_derivatives({layer_id})
        if self.source_layer_id == layer_id:
            self.source_layer_id = None
            self.image_name = ""
        return self.composition.delete_layer(layer_id)

    def clone_layer_image(self, source_layer, target_layer) -> bool:
        source = self.open_layer_image_path(source_layer)
        if source is None:
            target_layer.image_path = ""
            return False
        rel, target = self._canonical_layer_image_path(target_layer, source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        target_layer.image_path = rel
        return True

    def open_layer_image_path(self, layer) -> Path | None:
        rel = getattr(layer, "image_path", "")
        path = self.dir / rel if rel else None
        return path if path and path.exists() else None

    def owned_state_snapshot(self) -> dict:
        rels = {
            rel
            for layer in self.composition.layers
            for rel in (getattr(layer, "image_path", ""),)
            if rel
        }
        rels.update(
            rel for region in self.regions
            for rel in (region.mask_path, region.preview_path) if rel
        )
        rels.update(
            str(mask.get("path")) for mask in self.field_masks if mask.get("path")
        )
        assets = {}
        for rel in rels:
            path = self.dir / rel
            if path.exists():
                assets[rel] = path.read_bytes()
        return {
            "composition": self.composition.to_dict(include_svg=True),
            "source_layer_id": self.source_layer_id,
            "image_name": self.image_name,
            "regions": copy.deepcopy(
                [region.to_dict() for region in self.regions]),
            "selected_region_id": self.selected_region_id,
            "field_masks": copy.deepcopy(self.field_masks),
            "params": copy.deepcopy(self.params),
            "assets": assets,
        }

    def restore_owned_state(self, snapshot: dict) -> None:
        self.composition = Composition.from_dict(
            copy.deepcopy(snapshot.get("composition")))
        self.source_layer_id = snapshot.get("source_layer_id") or None
        self.image_name = str(snapshot.get("image_name") or "")
        self.regions = [
            Region.from_dict(data) for data in snapshot.get("regions") or []
        ]
        self.selected_region_id = snapshot.get("selected_region_id") or None
        self.field_masks = copy.deepcopy(snapshot.get("field_masks") or [])
        self.params = copy.deepcopy(snapshot.get("params") or self.params)
        for rel, data in (snapshot.get("assets") or {}).items():
            path = self.dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    # ── regions ─────────────────────────────────────────────────────────────
    def get_region(self, region_id: str | None) -> Region | None:
        if not region_id:
            return None
        return next((r for r in self.regions if r.id == region_id), None)

    def add_region(
        self,
        name: str,
        mask,
        positive_points: list[dict] | None = None,
        negative_points: list[dict] | None = None,
        bbox_px: dict | None = None,
    ) -> Region:
        self.ensure_dirs()
        rid = uuid.uuid4().hex[:10]
        mask_path = f"regions/{rid}.png"
        (self.dir / mask_path).parent.mkdir(parents=True, exist_ok=True)
        mask.convert("L").save(self.dir / mask_path)
        now = time.time()
        region = Region(
            id=rid,
            name=name or "Region",
            mask_path=mask_path,
            source_layer_id=self.source_layer_id or "",
            bbox_px=bbox_px,
            positive_points=list(positive_points or []),
            negative_points=list(negative_points or []),
            created_at=now,
            updated_at=now,
        )
        self.regions.append(region)
        self.selected_region_id = region.id
        self.save()
        return region

    def update_region(self, region_id: str, **changes) -> Region | None:
        region = self.get_region(region_id)
        if region is None:
            return None
        if "name" in changes:
            region.name = str(changes["name"] or region.name)
        if "mask" in changes:
            mask = changes["mask"]
            mask.convert("L").save(self.dir / region.mask_path)
        if "positive_points" in changes:
            region.positive_points = list(changes["positive_points"] or [])
        if "negative_points" in changes:
            region.negative_points = list(changes["negative_points"] or [])
        if "bbox_px" in changes:
            region.bbox_px = changes["bbox_px"]
        region.updated_at = time.time()
        self.selected_region_id = region.id
        self.save()
        return region

    def delete_region(self, region_id: str) -> bool:
        region = self.get_region(region_id)
        if region is None:
            return False
        self.regions = [r for r in self.regions if r.id != region_id]
        if self.selected_region_id == region_id:
            self.selected_region_id = self.regions[-1].id if self.regions else None
        for rel in (region.mask_path, region.preview_path):
            if rel:
                try:
                    (self.dir / rel).unlink()
                except FileNotFoundError:
                    pass
        self._scrub_layer_references({region_id}, set(), set())
        self.save_composition_layers()
        return True

    def open_region_mask(self, region_id: str):
        region = self.get_region(region_id)
        if region is None or not region.mask_path:
            return None
        path = self.dir / region.mask_path
        if not path.exists():
            return None
        with Image.open(path) as mask:
            return mask.convert("L")

    def open_region_image(self, region_id: str):
        region = self.get_region(region_id)
        layer = next(
            (item for item in self.composition.layers
             if region and item.id == region.source_layer_id),
            None,
        )
        image = self.open_layer_image(layer) if layer else None
        mask = self.open_region_mask(region_id)
        if image is None or mask is None:
            return None
        return apply_mask_to_alpha(image, mask)

    # ── painted field masks (grayscale, drive spatial parameter fields) ──────
    def get_field_mask(self, fid: str | None) -> dict | None:
        if not fid:
            return None
        return next((m for m in self.field_masks if m.get("id") == fid), None)

    def add_field_mask(self, name: str, image) -> dict:
        self.ensure_dirs()
        fid = f"fm_{uuid.uuid4().hex[:8]}"
        rel = f"fields/{fid}.png"
        (self.dir / rel).parent.mkdir(parents=True, exist_ok=True)
        image.convert("L").save(self.dir / rel)
        mask = {
            "id": fid,
            "name": str(name or "Field mask"),
            "path": rel,
            "source_layer_id": self.source_layer_id or "",
        }
        self.field_masks.append(mask)
        self.save()
        return mask

    def open_field_mask(self, fid: str | None):
        mask = self.get_field_mask(fid)
        if mask is None:
            return None
        path = self.dir / mask["path"]
        if not path.exists():
            return None
        with Image.open(path) as img:
            return img.convert("L")

    def open_layer_field_mask(self, layer, fid: str | None):
        mask = self.get_field_mask(fid)
        expected_source_id = str(
            (layer.source or {}).get("raster_source_layer_id") or layer.id
        )
        if (
            mask is None
            or (
                mask.get("source_layer_id")
                and mask.get("source_layer_id") != expected_source_id
            )
        ):
            return None
        return self.open_field_mask(fid)

    def delete_field_mask(self, fid: str) -> bool:
        mask = self.get_field_mask(fid)
        if mask is None:
            return False
        self.field_masks = [m for m in self.field_masks if m.get("id") != fid]
        try:
            (self.dir / mask["path"]).unlink()
        except FileNotFoundError:
            pass
        self._scrub_layer_references(set(), {fid}, set())
        self.save_composition_layers()
        return True

    # ── source image ─────────────────────────────────────────────────────────
    def set_image(self, data: bytes, filename: str) -> None:
        """Compatibility helper: import/replace an actual raster layer.

        There is deliberately no project-global source file. Callers that only
        need an analysis source still get one, but it is a real layer-owned
        raster and follows the same deletion rules as the UI import route.
        """
        self.ensure_dirs()
        layer = self.source_layer()
        if layer is None:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
            layer = self.composition.add_raster_layer(
                Path(filename).stem or "Image", width, height,
                {"filename": filename,
                 "natural_width": width, "natural_height": height},
            )
        self.set_layer_image(layer, data, filename)
        self.activate_source_layer(layer, filename)
        self.save_composition_layers()

    def open_image(self) -> Image.Image | None:
        ip = self.image_path
        if ip and ip.exists():
            with Image.open(ip) as image:
                return image.copy()
        return None

    # ── raster layers ─────────────────────────────────────────────────────────
    def set_layer_image(self, layer, data: bytes, filename: str) -> None:
        """Persist an imported image as a raster layer's own file."""
        self.ensure_dirs()
        suffix = Path(filename).suffix.lower() or ".png"
        layer.image_path = f"layers/{layer.id}{suffix}"
        (self.dir / layer.image_path).write_bytes(data)

    def open_layer_image(self, layer) -> Image.Image | None:
        path = self.open_layer_image_path(layer) if layer is not None else None
        if path:
            with Image.open(path) as image:
                return image.copy()
        return None

    def open_layer_region_image(self, layer, region_id: str):
        region = self.get_region(region_id)
        expected_source_id = str(
            (layer.source or {}).get("raster_source_layer_id") or layer.id
        )
        if (
            region is None
            or (
                region.source_layer_id
                and region.source_layer_id != expected_source_id
            )
        ):
            return None
        image = self.open_layer_image(layer)
        mask = self.open_region_mask(region_id)
        if image is None or mask is None:
            return None
        return apply_mask_to_alpha(image, mask)

    # ── versions ─────────────────────────────────────────────────────────────
    def add_version(
        self,
        thumbnail: Image.Image,
        name: str = "",
        notes: str = "",
    ) -> Version:
        """Snapshot the composition, its settings, and a preview of the page.

        Versions used to come in two shapes: a composition snapshot, or — from
        the single-Drawing pipeline — settings plus a thumbnail and nothing to
        restore. Only the first is produced now. Versions saved in the old shape
        still load; see load_version, which restores settings alone when a
        version carries no snapshot.
        """
        self.ensure_dirs()
        vid = uuid.uuid4().hex[:8]
        vdir = self.versions_dir / vid
        vdir.mkdir(parents=True, exist_ok=True)
        thumbnail.save(vdir / "thumb.png")
        composition_snapshot = f"versions/{vid}/composition.json"
        snapshot = self.composition.to_dict(include_svg=True)
        for item in snapshot["layers"]:
            rel = item.get("image_path") or ""
            source = self.dir / rel if rel else None
            if source and source.exists():
                saved_rel = (
                    f"versions/{vid}/rasters/{item['id']}{source.suffix.lower() or '.png'}"
                )
                target = self.dir / saved_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                item["image_path"] = saved_rel
        (self.dir / composition_snapshot).write_text(
            json.dumps(snapshot, indent=2), encoding="utf-8")
        v = Version(
            id=vid,
            name=name or self.pfm_id.replace("_", " ").title(),
            pfm_id=self.pfm_id,
            params=dict(self.params),
            area=self.area.to_dict(),
            drawing_set=self.drawing_set.to_dict(),
            image_name=self.image_name,
            notes=notes,
            thumbnail=f"versions/{vid}/thumb.png",
            composition_snapshot=composition_snapshot,
        )
        self.versions.insert(0, v)
        self.save()
        return v

    def get_version(self, vid: str) -> Version | None:
        return next((v for v in self.versions if v.id == vid), None)

    def load_version(self, vid: str) -> bool:
        """Restore a version's settings into the project's current state."""
        v = self.get_version(vid)
        if not v:
            return False
        restored_composition = None
        if v.composition_snapshot:
            try:
                snapshot = json.loads(
                    (self.dir / v.composition_snapshot).read_text(encoding="utf-8")
                )
                if not isinstance(snapshot, dict) or not isinstance(snapshot.get("layers"), list):
                    raise ValueError("invalid composition snapshot")
                restored_composition = Composition.from_dict(snapshot)
            except (OSError, json.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
                raise VersionSnapshotError(
                    "Version snapshot is unavailable or invalid"
                ) from exc

        self.pfm_id = v.pfm_id
        self.params = dict(v.params)
        self.area = DrawingArea.from_dict(v.area)
        self.drawing_set = DrawingSet.from_dict(v.drawing_set)
        if restored_composition is not None:
            self.composition = restored_composition
            candidates = [
                layer for layer in self.composition.layers
                if layer.image_path and self._image_layer(layer)
            ]
            named = next(
                (
                    layer for layer in reversed(candidates)
                    if str(layer.source.get("filename") or "") == v.image_name
                ),
                None,
            )
            source = named or next(
                (layer for layer in reversed(candidates) if layer.kind == "raster"),
                None,
            )
            self.source_layer_id = source.id if source else None
            self.image_name = str(v.image_name or (
                source.source.get("filename") if source else "") or "")
            # The snapshot carries whatever page it was saved with (A3 for any
            # version taken before the page was derived). The restored area is
            # authoritative, so re-derive rather than trust the snapshot.
            self.sync_page_from_area()
            self.save_composition_layers()
        else:
            self.sync_page_from_area()
            self.save()
        return True

    def delete_version(self, vid: str) -> bool:
        v = self.get_version(vid)
        if not v:
            return False
        self.versions = [x for x in self.versions if x.id != vid]
        shutil.rmtree(self.versions_dir / vid, ignore_errors=True)
        self.save()
        return True

    def reorder_version(self, vid: str, direction: int) -> bool:
        ids = [v.id for v in self.versions]
        if vid not in ids:
            return False
        i = ids.index(vid)
        j = i + (1 if direction > 0 else -1)
        if 0 <= j < len(self.versions):
            self.versions[i], self.versions[j] = self.versions[j], self.versions[i]
            self.save()
            return True
        return False

    def clear_versions(self) -> None:
        for v in self.versions:
            shutil.rmtree(self.versions_dir / v.id, ignore_errors=True)
        self.versions = []
        self.save()


def get_or_create(pid: str = "default") -> Project:
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    p = Project.load(pid)
    p.ensure_dirs()
    if not (p.dir / "project.json").exists():
        p.save()
    return p


def list_projects() -> list[dict]:
    """All projects on disk, most-recently-modified first."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for d in PROJECTS_DIR.iterdir():
        manifest = d / "project.json"
        if not (d.is_dir() and manifest.exists()):
            continue
        try:
            name = json.loads(manifest.read_text()).get("name", d.name)
        except Exception:
            name = d.name
        out.append({"id": d.name, "name": name, "mtime": manifest.stat().st_mtime})
    out.sort(key=lambda p: p["mtime"], reverse=True)
    return out


def create_project(name: str = "Untitled") -> Project:
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    p = Project(uuid.uuid4().hex[:10])
    p.name = name or "Untitled"
    p.ensure_dirs()
    p.save()
    return p


def delete_project(pid: str) -> None:
    shutil.rmtree(PROJECTS_DIR / pid, ignore_errors=True)
