// What a project is configured with and what it produces: drawing area, pen
// set, the shape library, versions and export. Mirrors web/routes/artifacts.py.

import { studio, pushLog, reportError } from "../state.svelte";
import type { Composition } from "../generated/contracts";
import type {
  AreaT,
  DrawingSetT,
  Param,
  Pen,
  VersionT,
} from "../types";
import { jget, jpost } from "./http";
import { currentGeneration, isCurrentProject } from "./projectGeneration";
import { applyComposition } from "./composition";
import { restoreGeneratorLayer } from "./generators";

// Active export request, so the Cancel button can abort it client-side while
// /api/export/cancel stops the server-side compose.
let exportController: AbortController | null = null;

export async function saveArea() {
  if (!studio.area) return;
  await jpost("/api/area", studio.area);
}

export async function savePens() {
  if (!studio.drawingSet) return;
  await jpost("/api/pens", studio.drawingSet);
}

export async function loadLibrary(name: string) {
  const j = await jget<{ pens: Pen[] }>(
    `/api/pens/library/${encodeURIComponent(name)}`,
  );
  if (studio.drawingSet) studio.drawingSet.pens = j.pens;
  await savePens();
}

export async function uploadShapeSvg(file: File) {
  const fd = new FormData();
  fd.append("file", file);
  const r = await fetch("/api/shapes", { method: "POST", body: fd });
  const j = (await r.json()) as {
    error?: string;
    pfms: typeof studio.pfms;
    shape: { id: string; name: string; source: string };
  };
  if (!r.ok) {
    reportError("Shape upload error", j.error || "Shape upload failed");
    return null;
  }
  studio.pfms = j.pfms;
  pushLog(`Installed dither shape ${j.shape.name}`);
  return j.shape as { id: string; name: string; source: string };
}

export async function refreshVersions(generation = currentGeneration()) {
  const j = await jget<{ versions: VersionT[] }>("/api/versions");
  if (!isCurrentProject(generation)) return false;
  studio.versions = j.versions;
  return true;
}

export async function saveVersion(name: string, notes: string) {
  await jpost("/api/versions", { name, notes });
  await refreshVersions();
}

export async function deleteVersion(id: string) {
  await jpost(`/api/versions/${id}`, undefined, "DELETE");
  await refreshVersions();
}

export async function rateVersion(id: string, rating: number) {
  await jpost(`/api/versions/${id}`, { rating }, "PATCH");
  await refreshVersions();
}

export async function moveVersion(id: string, direction: number) {
  await jpost(`/api/versions/${id}/move`, { direction });
  await refreshVersions();
}

export async function clearVersions() {
  await jpost("/api/versions/clear");
  await refreshVersions();
}

export async function loadVersion(id: string) {
  const j = await jpost<{
    pfm_id: string;
    schema: Param[];
    params: Record<string, any>;
    area: AreaT;
    drawing_set: DrawingSetT;
    composition?: Composition;
  }>(`/api/versions/${id}/load`);
  studio.pfmId = j.pfm_id;
  studio.schema = j.schema;
  studio.params = j.params;
  studio.area = j.area;
  studio.drawingSet = j.drawing_set;
  pushLog("Loaded version");
  if (j.composition) {
    // The snapshot *is* the result: apply it and settle, rather than
    // regenerating artwork the user already approved.
    applyComposition({ composition: j.composition });
    const restoredLayer = studio.selectedLayer;
    await restoreGeneratorLayer(restoredLayer);
    studio.previewSvg = null;
    studio.stats = null;
    studio.plotEstimate = null;
    studio.plotProgress = null;
    studio.processing = false;
    studio.progress = 1;
    studio.status = "Ready";
  } else {
    // Versions saved before composition snapshots existed carry only params,
    // and the whole-image pipeline that could replay them is gone. Restore
    // the settings and let the user hit Apply rather than silently doing
    // nothing (or silently regenerating something they didn't ask for).
    studio.processing = false;
    studio.progress = 0;
    studio.status = "Version settings restored — press Apply to regenerate";
    pushLog("Version predates layer snapshots; settings restored, not regenerated");
  }
}

export function exportUrl(split = false) {
  return split ? "/api/export?split=1" : "/api/export";
}

// Fetch the export (so we get progress via the event stream + real error
// handling) and trigger a download from the resulting blob.
export async function exportSvg(split = false) {
  if (studio.exporting) return;
  const controller = new AbortController();
  exportController = controller;
  studio.exporting = true;
  studio.processing = true;
  studio.progress = 0;
  studio.status = "Exporting…";
  try {
    const res = await fetch(exportUrl(split), { signal: controller.signal });
    if (res.status === 409) {
      studio.status = "Export canceled"; // server stopped mid-compose
      return;
    }
    if (!res.ok) {
      const detail = await res.json().catch(() => ({}));
      throw new Error(detail?.error || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = split ? "plot_layers.zip" : "plot.svg";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    studio.status = "Exported";
  } catch (e: unknown) {
    if (e instanceof Error && e.name === "AbortError") studio.status = "Export canceled";
    else reportError("Export failed", e);
  } finally {
    studio.exporting = false;
    studio.processing = false;
    studio.progress = 0;
    exportController = null;
  }
}

export async function cancelExport() {
  exportController?.abort();
  try {
    await fetch("/api/export/cancel", { method: "POST" });
  } catch {
    /* server already finished or unreachable */
  }
}
