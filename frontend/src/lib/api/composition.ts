// The layer stack: applying server payloads to state, and every mutation of a
// layer's geometry, visibility, order or lifetime. Mirrors web/routes/composition.py.

import { studio, pushLog, reportError } from "../state.svelte";
import { plotPlayback } from "../plotPlayback.svelte";
import type {
  CompositionPayload,
  FieldMask,
  MaskShape,
  Region,
} from "../generated/contracts";
import { jget, jpost } from "./http";
import { restoreGeneratorLayer } from "./generators";
import { refreshEstimate } from "./plotting";

type SourceStatePayload = {
  image_name?: string;
  image_url?: string | null;
  image_width?: number;
  image_height?: number;
  regions?: Region[];
  selected_region_id?: string | null;
  field_masks?: FieldMask[];
};

function applySourceState(payload: SourceStatePayload) {
  if (!("image_url" in payload)) return;
  studio.imageUrl = payload.image_url ?? null;
  studio.imageName = payload.image_name ?? "";
  studio.imageW = payload.image_width ?? 0;
  studio.imageH = payload.image_height ?? 0;
  studio.regions = payload.regions ?? [];
  studio.selectedRegionId = payload.selected_region_id ?? null;
  studio.fieldMasks = payload.field_masks ?? [];
  if (!studio.imageUrl) {
    studio.regionSelecting = false;
    studio.fieldPaint = null;
    studio.regionDraftMask = null;
    studio.regionDraftBbox = null;
    studio.regionPositivePoints = [];
    studio.regionNegativePoints = [];
  }
}

export function applyComposition(payload: CompositionPayload, resetPreview = true) {
  if (payload?.composition) studio.composition = payload.composition;
  if (payload && "svg" in payload) studio.previewSvg = payload.svg ?? null;
  // A user layer change (visibility, geometry, order) invalidates a loaded
  // preview so it can't show a now-hidden/removed layer. resetPreview=false
  // for continuous non-user updates (live cavalry frames) that would else
  // nuke a just-loaded preview every frame.
  if (resetPreview && (plotPlayback.loaded || plotPlayback.loading)) plotPlayback.reset();
}

export async function refreshComposition() {
  const j = await jget<CompositionPayload>("/api/composition");
  applyComposition(j, false);
  return j;
}

export async function patchLayer(id: string, data: Record<string, any>) {
  const j = await jpost<CompositionPayload>(
    `/api/composition/layers/${id}`,
    data,
    "PATCH",
  );
  applyComposition(j);
  await refreshEstimate(true);
  return j;
}

export async function cropToContent(id: string) {
  const j = await jpost<CompositionPayload>(
    `/api/composition/layers/${id}/crop-to-content`,
  );
  applyComposition(j);
  await refreshEstimate(true);
  return j;
}

export async function clearCrop(id: string) {
  return patchLayer(id, { crop: null });
}

export async function setMask(id: string, mask: MaskShape) {
  return patchLayer(id, { mask });
}

export async function clearMask(id: string) {
  return patchLayer(id, { mask: null });
}

export async function selectLayer(id: string) {
  if (!id) return;
  await patchLayer(id, { selected: true });
  await restoreGeneratorLayer(studio.selectedLayer);
}

// Clear the target so the next generate / upload creates a new layer.
export async function newLayer() {
  const j = await jpost<CompositionPayload>("/api/composition/new-layer");
  applyComposition(j);
  await refreshEstimate(true);
  return j;
}

// Create a concrete, selected generator layer before it has any linework.
// Its source metadata makes the generator editor restorable immediately.
export async function addGeneratorLayer() {
  const j = await jpost<CompositionPayload>(
    "/api/composition/generator-layer",
    {
      generator_id: studio.generatorId,
      params: studio.genParams,
    },
  );
  applyComposition(j);
  await refreshEstimate(true);
  return j;
}

// Create a concrete, selectable empty path-finding layer (Photoshop-style
// "new layer" you then apply an algorithm to via the Path Finding window).
export async function addPathfindingLayer(region_id?: string | null) {
  const sourceLayer = studio.selectedLayer;
  const j = await jpost<CompositionPayload>("/api/composition/add-layer", {
    region_id: region_id ?? undefined,
    source_layer_id: sourceLayer?.image_path ? sourceLayer.id : undefined,
  });
  applyComposition(j);
  await refreshEstimate(true);
  return j;
}

// Armed Cavalry capture layer: receives live frames from the Cavalry bridge.
export async function addCavalryLayer() {
  const j = await jpost<CompositionPayload>("/api/composition/cavalry-layer");
  applyComposition(j);
  return j;
}

// Answer the "Cavalry reconnected" prompt.
export async function cavalrySession(action: "new" | "continue" | "dismiss") {
  const j = await jpost<CompositionPayload>("/api/cavalry/session", { action });
  studio.cavalryPrompt = null;
  if (j.composition) applyComposition(j);
  return j;
}

// Re-arm a Cavalry layer as the live target (undoes an earlier "Ignore").
export async function cavalryReconnect(layerId: string) {
  studio.status = "Reconnecting Cavalry…";
  const j = await jpost<CompositionPayload & { captured: boolean }>(
    "/api/cavalry/reconnect",
    { layer_id: layerId },
  );
  if (j.composition) applyComposition(j);
  // captured → a buffered frame was applied, layer is live now. Otherwise the
  // layer is armed and the next Cavalry post will bind (nudge a shape to send).
  studio.cavalryAwaitingSync = !j.captured;
  studio.status = j.captured
    ? "Cavalry live — synced"
    : "Cavalry armed — waiting for next frame (nudge something in Cavalry)";
  return j;
}

export async function duplicateLayer(id: string) {
  const j = await jpost<CompositionPayload>(
    `/api/composition/layers/${id}/duplicate`,
  );
  applyComposition(j);
  await refreshEstimate(true);
}

export async function deleteLayer(id: string) {
  const j = await jpost<CompositionPayload & SourceStatePayload>(
    `/api/composition/layers/${id}`,
    undefined,
    "DELETE",
  );
  applyComposition(j);
  applySourceState(j);
  await refreshEstimate(true);
}

export async function undoComposition() {
  try {
    const j = await jpost<CompositionPayload & SourceStatePayload>(
      "/api/composition/undo",
      {},
    );
    applyComposition(j);
    applySourceState(j);
    pushLog(`Undid ${j.undone ?? "last change"}`);
    await refreshEstimate(true);
  } catch (e) {
    pushLog("Nothing to undo");
  }
}

export async function moveLayer(id: string, direction: number) {
  const j = await jpost<CompositionPayload>(
    `/api/composition/layers/${id}/move`,
    { direction },
  );
  applyComposition(j);
  await refreshEstimate(true);
}

export async function uploadSvg(file: File) {
  studio.status = `Loading ${file.name}…`;
  const fd = new FormData();
  fd.append("file", file);
  const r = await fetch("/api/upload", { method: "POST", body: fd });
  const j = (await r.json()) as CompositionPayload & SourceStatePayload & {
    name: string;
    error?: string;
  };
  if (!r.ok) {
    reportError("SVG load error", j.error || "SVG upload failed");
    throw new Error(j.error || "SVG upload failed");
  }
  applyComposition(j);
  applySourceState(j);
  if (!j.image_url) studio.imageName = j.name;
  studio.processing = false;
  studio.progress = 0;
  studio.status = "Ready";
  studio.placement = { x: 0, y: 0 };
  studio.stats = null;
  studio.plotProgress = null;
  // Deliberately no refreshEstimate: an upload is not a plot-time change the
  // user is waiting on, and the estimate re-parses the whole drawing.
  pushLog(`Loaded SVG ${j.name}`);
}
