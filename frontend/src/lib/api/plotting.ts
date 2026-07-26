// Driving the machine: the plot lifecycle, the resumable job, the estimate,
// the preview feed and manual control. Mirrors web/routes/plotting.py and
// web/routes/machine.py.

import { studio, pushLog } from "../state.svelte";
import type { PlotEstimate, PlotJob, PlotPen } from "../generated/contracts";
import type { PlotPreview } from "../types";
import { jget, jpost } from "./http";
import { patchLayer } from "./composition";

/** Legacy numeric and current named reordering settings normalize to one shape. */
export function normalizeReordering(value: any) {
  const key = String(value).trim().toLowerCase().replace(/[-\s]/g, "_");
  const aliases: Record<string, string> = {
    "0": "none",
    "false": "none",
    none: "none",
    off: "none",
    "1": "nearest",
    nearest: "nearest",
    nearest_neighbor: "nearest",
    nearest_neighbour: "nearest",
    "2": "nearest_reversible",
    nearest_reverse: "nearest_reversible",
    nearest_reversible: "nearest_reversible",
    reversible: "nearest_reversible",
    "3": "two_opt",
    twoopt: "two_opt",
    "2opt": "two_opt",
    "2_opt": "two_opt",
    two_opt: "two_opt",
  };
  return aliases[key] ?? "nearest";
}

export async function plot() {
  studio.plotProgress = null;
  const j = await jpost<{ job: PlotJob }>("/api/plot").catch((e) => {
    pushLog("Plot error: " + e.message);
    return null;
  });
  if (j?.job) studio.plotJob = j.job;
}

export async function resumePlot() {
  studio.plotProgress = null;
  const j = await jpost<{ job: PlotJob }>("/api/plot/resume");
  if (j.job) studio.plotJob = j.job;
  pushLog("Resume requested");
}

export async function stop() {
  await jpost("/api/stop").catch(() => {});
  await refreshPlotJob();
}

export async function saveSettings() {
  if (!studio.settings) return;
  const j = await jpost<{ cfg: Record<string, any> }>(
    "/api/settings",
    studio.settings,
  );
  studio.settings = { ...j.cfg, reordering: normalizeReordering(j.cfg.reordering) };
  pushLog(`Plotter settings saved · ${j.cfg.port}`);
}

export async function refreshEstimate(silent = false) {
  // The estimate is only shown on the Plot step, but computing it re-parses the
  // whole drawing (tens of thousands of dots) with svgelements — ~30s, minutes
  // with occlusion clipping. Layer mutations call this after every change, so
  // skip it off the Plot step; entering Plot refreshes it. This is what makes
  // show/hide and occlusion toggles feel instant.
  if (studio.step !== "plot") return null;
  const r = await fetch("/api/plot/estimate");
  const j = (await r.json().catch(() => ({}))) as Partial<PlotEstimate> & {
    error?: string;
  };
  if (!r.ok) {
    studio.plotEstimate = null;
    if (!silent) pushLog("Estimate error: " + (j.error || r.statusText));
    return null;
  }
  studio.plotEstimate = j as PlotEstimate;
  return studio.plotEstimate;
}

export async function fetchPlotPreview(): Promise<PlotPreview | null> {
  const r = await fetch("/api/plot/preview-paths");
  const j = await r.json().catch(() => ({}));
  if (!r.ok) {
    pushLog("Preview error: " + (j.error || r.statusText));
    return null;
  }
  return j as PlotPreview;
}

export async function refreshPlotJob() {
  const j = await jget<PlotJob>("/api/plot/job");
  studio.plotJob = j;
  return j;
}

export async function discardPlotJob() {
  await jpost("/api/plot/discard");
  studio.plotJob = { exists: false, resumable: false };
  studio.plotProgress = null;
  pushLog("Saved plot job discarded");
}

export async function plotPens(): Promise<{ multi: boolean; pens: PlotPen[] }> {
  const j = await jget<{ multi: boolean; pens: PlotPen[] }>(
    "/api/plot/pens",
  ).catch(() => ({ multi: false, pens: [] }));
  return { multi: !!j.multi, pens: j.pens ?? [] };
}

export async function confirmPen() {
  studio.penChange = null;
  await jpost("/api/plot/confirm-pen").catch((e) => pushLog("Confirm pen error: " + e.message));
}

export async function savePlacement(silent = true) {
  const layer = studio.selectedLayer;
  if (layer) {
    await patchLayer(layer.id, { x: layer.x, y: layer.y });
    if (!silent) {
      pushLog(`Layer saved · x ${layer.x.toFixed(1)} · y ${layer.y.toFixed(1)} mm`);
    }
    return;
  }
  await jpost("/api/placement", studio.placement);
  await refreshEstimate(true);
  if (!silent) {
    pushLog(`Placement saved · x ${studio.placement.x.toFixed(1)} · y ${studio.placement.y.toFixed(1)} mm`);
  }
}

export async function manual(cmd: string, data: Record<string, any> = {}) {
  const j = await jpost<{ status?: string }>("/api/manual", { cmd, ...data });
  if (j.status) studio.machineStatus = j.status;
  return j;
}
