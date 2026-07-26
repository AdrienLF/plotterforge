// The source image and what gets carved out of it: SAM2 segmentation, saved
// regions, and field masks. Mirrors web/routes/segmentation.py.

import { studio, pushLog, reportError } from "../state.svelte";
import type { SegmentationPromptT } from "../types";
import type {
  BoundingBox,
  CompositionPayload,
  FieldMask,
  RegionsPayload,
  SegmentationStatus,
} from "../generated/contracts";
import { jget, jpost } from "./http";
import { currentGeneration, isCurrentProject } from "./projectGeneration";
import { applyComposition } from "./composition";

let samPollTimer: ReturnType<typeof setTimeout> | null = null;

// Poll SAM setup status every 1.5s until ready/error, so the UI shows live
// install/download progress without blocking any request.
function scheduleSamPoll() {
  if (samPollTimer) return;
  samPollTimer = setTimeout(async () => {
    samPollTimer = null;
    let s: SegmentationStatus;
    try {
      s = await jget<SegmentationStatus>("/api/segmentation/status");
    } catch {
      return; // give up quietly; re-selecting the model retriggers polling
    }
    studio.segmentationStatus = s;
    if (!s.available && s.setup_state !== "error" && s.auto_setup !== false) {
      scheduleSamPoll();
    } else if (s.available) {
      pushLog("AI segmentation ready");
    }
  }, 1500);
}

export function applyRegions(payload: RegionsPayload) {
  if (payload?.regions) studio.regions = payload.regions;
  if (payload && "selected_region_id" in payload) {
    studio.selectedRegionId = payload.selected_region_id ?? null;
  }
}

export function clearRegionDraft() {
  studio.regionDraftMask = null;
  studio.regionDraftBbox = null;
  studio.regionPositivePoints = [];
  studio.regionNegativePoints = [];
}

export async function selectRegion(id: string) {
  studio.selectedRegionId = id || null;
}

export async function setSamModel(model: string) {
  try {
    studio.segmentationStatus = await jpost<SegmentationStatus>(
      "/api/segmentation/model",
      { model },
    );
    pushLog(`SAM model → ${model.replace("sam2.1_hiera_", "")}`);
    scheduleSamPoll();
  } catch (e) {
    pushLog("SAM model error: " + (e instanceof Error ? e.message : String(e)));
  }
}

// Poll segmentation status while the model is still installing/downloading so
// the UI reflects live setup progress.
export function watchSamSetup() {
  const s = studio.segmentationStatus;
  if (s && !s.available && s.setup_state !== "error" && s.auto_setup !== false) {
    scheduleSamPoll();
  }
}

export async function predictRegion(prompt?: SegmentationPromptT) {
  const generation = currentGeneration();
  const body = prompt ?? {
    positive_points: studio.regionPositivePoints,
    negative_points: studio.regionNegativePoints,
  };
  if (!body.positive_points.length) {
    pushLog("Add a positive region click first");
    return null;
  }
  studio.regionPredicting = true;
  try {
    const j = await jpost<{
      mask_png: string;
      bbox_px: BoundingBox | null;
      positive_points: { x: number; y: number }[];
      negative_points: { x: number; y: number }[];
    }>("/api/segmentation/predict", body);
    // A prediction can outlive the project it was asked for: SAM2 on CPU takes
    // seconds. Dropping the result is the only correct answer once the project
    // has moved on — the mask describes an image that is no longer open.
    if (!isCurrentProject(generation)) return null;
    studio.regionDraftMask = j.mask_png;
    studio.regionDraftBbox = j.bbox_px ?? null;
    studio.regionPositivePoints = j.positive_points ?? body.positive_points;
    studio.regionNegativePoints = j.negative_points ?? body.negative_points;
    return j;
  } catch (e) {
    if (isCurrentProject(generation)) {
      pushLog("Region prediction error: " + (e instanceof Error ? e.message : String(e)));
    }
    return null;
  } finally {
    if (isCurrentProject(generation)) studio.regionPredicting = false;
  }
}

export async function saveRegion(name = "Region", invert = false) {
  if (!studio.regionDraftMask) {
    pushLog("No region mask to save");
    return null;
  }
  const j = await jpost<RegionsPayload>("/api/regions", {
    name,
    mask_png: studio.regionDraftMask,
    bbox_px: studio.regionDraftBbox,
    positive_points: studio.regionPositivePoints,
    negative_points: studio.regionNegativePoints,
    invert,
  });
  applyRegions(j);
  clearRegionDraft();
  studio.regionSelecting = false;
  pushLog(`Saved region ${j.region?.name ?? name}`);
  return j.region;
}

export async function renameRegion(id: string, name: string) {
  const j = await jpost<RegionsPayload>(`/api/regions/${id}`, { name }, "PATCH");
  applyRegions(j);
}

export async function deleteRegion(id: string) {
  const j = await jpost<RegionsPayload>(
    `/api/regions/${id}`,
    undefined,
    "DELETE",
  );
  applyRegions(j);
  if (studio.selectedRegionId === id) studio.selectedRegionId = j.selected_region_id ?? null;
}

export async function createFieldMask(name: string, dataUrl: string) {
  const j = await jpost<{ field_mask?: FieldMask }>("/api/fields", {
    name,
    image: dataUrl,
  });
  if (j.field_mask) {
    studio.fieldMasks = [...studio.fieldMasks, j.field_mask];
    pushLog(`Saved field mask ${j.field_mask.name}`);
  }
  return j.field_mask ?? null;
}

export async function deleteFieldMask(id: string) {
  await jpost(`/api/fields/${id}`, undefined, "DELETE");
  studio.fieldMasks = studio.fieldMasks.filter((m) => m.id !== id);
}

export async function renameFieldMask(id: string, name: string) {
  const j = await jpost<{ field_mask?: FieldMask }>(
    `/api/fields/${id}`,
    { name },
    "PATCH",
  );
  studio.fieldMasks = studio.fieldMasks.map((m) =>
    m.id === id ? { ...m, name: j.field_mask?.name ?? name } : m,
  );
}

export async function uploadImage(
  file: File,
  options: { layerKind?: "raster" | "pathfinding" } = {},
) {
  studio.status = `Loading ${file.name}…`;
  try {
    const fd = new FormData();
    fd.append("file", file);
    if (options.layerKind) fd.append("layer_kind", options.layerKind);
    const r = await fetch("/api/image", { method: "POST", body: fd });
    const j = (await r.json()) as {
      image_url?: string;
      data_url?: string;
      layer_id?: string;
      name: string;
      width: number;
      height: number;
      composition?: CompositionPayload["composition"];
      error?: string;
    };
    if (!r.ok) throw new Error(j.error || "upload failed");
    studio.imageUrl = j.image_url ?? j.data_url ?? null;
    studio.imageName = j.name;
    studio.imageW = j.width;
    studio.imageH = j.height;
    studio.regions = [];
    studio.selectedRegionId = null;
    clearRegionDraft();
    // The import also created its requested image-owning layer, fitted into
    // the drawing area (a regular raster by default, or path finding).
    if (j.composition) applyComposition({ composition: j.composition });
    studio.status = "Ready";
    pushLog(`Loaded image ${j.name} (${j.width}×${j.height})`);
    return j;
  } catch (e) {
    reportError("Image load error", e);
    throw e;
  }
}
