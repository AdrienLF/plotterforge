// Path-finding models (PFMs): the schema behind the parameter panels, the
// per-layer style, and the run itself — the app's longest request.

import { studio, pushLog, reportError } from "../state.svelte";
import type { CompositionPayload } from "../generated/contracts";
import type { CompositionLayerT, Param, PathfindingStyleT } from "../types";
import { jget, jpost } from "./http";
import { currentGeneration, isCurrentProject } from "./projectGeneration";
import { applyComposition, patchLayer } from "./composition";
import { saveArea, savePens } from "./artifacts";
import { refreshEstimate } from "./plotting";

function paramDefaults(schema: Param[]): Record<string, any> {
  const out: Record<string, any> = {};
  for (const p of schema) out[p.name] = p.default;
  return out;
}

/** A layer's style with every field filled in, so patches merge predictably. */
export function layerStyle(layer: CompositionLayerT | null | undefined) {
  const style = (layer?.pathfinding_style ?? {}) as Partial<PathfindingStyleT>;
  return {
    enabled: style.enabled ?? true,
    pfm_id: style.pfm_id ?? studio.pfmId,
    params: { ...(style.params ?? {}) },
    status: style.status ?? "stale",
    error: style.error ?? "",
    cache: { ...(style.cache ?? {}) },
  };
}

export async function selectPfm(id: string, generation = currentGeneration()) {
  if (!isCurrentProject(generation)) return false;
  studio.pfmId = id;
  const sch = await jget<{ params: Param[] }>(`/api/pfm/${id}/schema`);
  if (!isCurrentProject(generation)) return false;
  studio.schema = sch.params;
  studio.params = { ...paramDefaults(sch.params), ...studio.params };
  // drop params not in the new schema
  const keep: Record<string, any> = {};
  for (const p of sch.params) keep[p.name] = studio.params[p.name] ?? p.default;
  studio.params = keep;
  return true;
}

export async function loadLayerStyleSchema(pfmId: string) {
  const sch = await jget<{ params: Param[] }>(`/api/pfm/${pfmId}/schema`);
  studio.layerStyleSchema = sch.params;
  return sch.params as Param[];
}

export async function patchLayerStyle(layerId: string, patch: Record<string, any>) {
  const layer = studio.composition.layers.find((item) => item.id === layerId);
  const next = { ...layerStyle(layer), ...patch };
  return patchLayer(layerId, { pathfinding_style: next });
}

export async function generateLayerPathfinding(id: string, opts: { draft?: boolean } = {}) {
  const layer = studio.composition.layers.find((item) => item.id === id);
  if (!layer) return;
  if (!layer.image_path) {
    pushLog("This layer has no raster source");
    return;
  }
  const style = layerStyle(layer);
  studio.processing = true;
  studio.status = opts.draft ? "Draft preview" : "Generating layer";
  studio.progress = 0;
  try {
    await saveArea();
    await savePens();
    const j = await jpost<
      CompositionPayload & {
        stats?: {
          total: number;
          length_mm: number;
          backend: string;
          per_pen: { name: string; colour: string; count: number }[];
        };
      }
    >(`/api/composition/layers/${id}/pathfinding/generate`, {
        pfm_id: style.pfm_id,
        params: style.params,
        region_id: layer.region_id,
        enabled: style.enabled,
        display_mode: layer.display_mode,
        area: studio.area,
        drawing_set: studio.drawingSet,
        draft: Boolean(opts.draft),
      });
    applyComposition(j);
    // The composition-first endpoint returns run stats in the response
    // (the legacy /api/process flow got them via the SSE "done" event).
    if (j?.stats) studio.stats = j.stats;
    studio.status = "Ready";
    studio.progress = 1;
    // Don't block "Ready" on the plot-time estimate — it re-parses the whole
    // drawing and can take a moment on dense stipples. Let it fill in after.
    if (!opts.draft) {
      void refreshEstimate(true);
      pushLog(`Generated layer ${layer.name}`);
    }
    return j;
  } catch (e) {
    reportError("Layer pathfinding error", e);
    return null;
  } finally {
    studio.processing = false;
  }
}
