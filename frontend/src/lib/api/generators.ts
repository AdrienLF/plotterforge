// Procedural generators: picking one, restoring the settings a layer was made
// with, and the coalescing redraw that makes slider drags feel live.

import { studio, reportError } from "../state.svelte";
import type { CompositionLayerT, Param } from "../types";
import { cloneData, jget, jpost } from "./http";
import { currentGeneration, isCurrentProject } from "./projectGeneration";

let genPending = false;
let genTimer: ReturnType<typeof setTimeout> | null = null;

function flushGenerate() {
  if (genTimer) clearTimeout(genTimer);
  genTimer = setTimeout(() => {
    if (!genPending || studio.processing) return;
    genPending = false;
    void generate();
  }, 0);
}

export async function selectGenerator(id: string, generation = currentGeneration()) {
  if (!isCurrentProject(generation)) return false;
  studio.generatorId = id;
  const sch = await jget<{
    params: Param[];
    editor?: string | null;
    defaults?: Record<string, any>;
    shape_types?: string[];
  }>(`/api/generate/${id}/schema`);
  if (!isCurrentProject(generation)) return false;
  studio.genSchema = sch.params;
  studio.generatorEditor = sch.editor ?? null;
  const defaults = cloneData(sch.defaults ?? {});
  studio.generatorDefaults = defaults;
  studio.generatorShapeTypes = sch.shape_types ?? [];
  const keep: Record<string, any> = {};
  for (const p of sch.params) keep[p.name] = studio.genParams[p.name] ?? p.default;
  if (studio.generatorEditor === "shape_field") {
    keep.shape_layers = cloneData(
      Array.isArray(studio.genParams.shape_layers)
        ? studio.genParams.shape_layers
        : defaults.shape_layers ?? [],
    );
  }
  studio.genParams = keep;
  return true;
}

export async function restoreGeneratorLayer(layer: CompositionLayerT | null | undefined) {
  if (layer?.kind !== "generate" || !layer.source?.generator_id) return false;
  const previousAutoRedraw = studio.autoRedraw;
  studio.autoRedraw = false;
  try {
    if (!await selectGenerator(layer.source.generator_id)) return false;
    studio.genParams = {
      ...studio.genParams,
      ...cloneData(layer.source.params ?? {}),
    };
    return true;
  } finally {
    studio.autoRedraw = previousAutoRedraw;
  }
}

export async function generate() {
  studio.processing = true;
  studio.status = "Generating";
  studio.progress = 0;
  await jpost("/api/generate", {
    generator_id: studio.generatorId,
    params: studio.genParams,
  }).catch((e) => {
    studio.processing = false;
    reportError("Generate error", e);
    flushGenerate();
  });
}

// Coalescing redraw: at most one generate in flight; the latest params are
// always rendered next. Gives near-real-time feedback while dragging sliders.
export function requestGenerate() {
  genPending = true;
  flushGenerate();
}
