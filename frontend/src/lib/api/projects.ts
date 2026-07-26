// Opening, creating and deleting projects — and `boot`, the one place that
// loads a project's entire world in order.
//
// Every entry point here starts a new generation before its first await, so a
// slower chain from the project being left cannot write into the one being
// opened.

import { studio } from "../state.svelte";
import { plotPlayback } from "../plotPlayback.svelte";
import type {
  CompositionPayload,
  FieldMasksPayload,
  PlotJob,
  ProjectPayload,
  RegionsPayload,
  SegmentationStatus,
} from "../generated/contracts";
import type { AreaT, DrawingSetT, PfmInfo } from "../types";
import { jget, jpost } from "./http";
import {
  beginProjectGeneration,
  isCurrentProject,
  reportBootError,
} from "./projectGeneration";
import { applyComposition } from "./composition";
import { applyRegions, watchSamSetup } from "./regions";
import { selectPfm } from "./pathfinding";
import { restoreGeneratorLayer, selectGenerator } from "./generators";
import { refreshVersions } from "./artifacts";
import { normalizeReordering } from "./plotting";

/** Abandon in-flight work without switching project (e.g. a destructive edit). */
export function invalidateProjectWork() {
  return beginProjectGeneration();
}

export function applyProject(payload: ProjectPayload) {
  if (payload?.projects) studio.projects = payload.projects;
  if (payload?.current) {
    studio.currentProject = { id: payload.current.id, name: payload.current.name };
    studio.imageName = payload.current.image_name || "";
    studio.imageUrl = payload.current.image_url ?? null;
    studio.imageW = payload.current.image_width ?? studio.imageW;
    studio.imageH = payload.current.image_height ?? studio.imageH;
    studio.selectedRegionId = payload.current.selected_region_id ?? studio.selectedRegionId;
  }
}

export async function boot(generation = beginProjectGeneration()) {
  try {
    const [list, gens, area, pens, settings, plotJob, composition, projects, regions, segStatus, fieldMasks] = await Promise.all([
      jget<{ pfms: PfmInfo[]; backend: string }>("/api/pfm/list"),
      jget<{ generators: { id: string; name: string }[] }>("/api/generate/list"),
      jget<{ area: AreaT; presets: Record<string, [number, number]> }>("/api/area"),
      jget<{ drawing_set: DrawingSetT; libraries: string[] }>("/api/pens"),
      jget<Record<string, any>>("/api/settings"),
      jget<PlotJob>("/api/plot/job"),
      jget<CompositionPayload>("/api/composition"),
      jget<ProjectPayload>("/api/projects"),
      jget<RegionsPayload>("/api/regions"),
      jget<SegmentationStatus>("/api/segmentation/status"),
      jget<FieldMasksPayload>("/api/fields"),
    ]);
    // Each sequential load below can be overtaken by another project opening,
    // so the guard is re-checked between them rather than only at the top.
    if (!isCurrentProject(generation)) return false;
    studio.pfms = list.pfms;
    studio.backend = list.backend;
    studio.generators = gens.generators;
    studio.area = area.area;
    studio.presets = area.presets;
    studio.drawingSet = pens.drawing_set;
    studio.libraries = pens.libraries;
    studio.settings = { ...settings, reordering: normalizeReordering(settings.reordering) };
    studio.plotJob = plotJob;
    applyComposition(composition);
    applyProject(projects);
    applyRegions(regions);
    studio.fieldMasks = fieldMasks?.field_masks ?? [];
    studio.segmentationStatus = segStatus;
    watchSamSetup();
    await selectPfm(studio.pfmId, generation);
    if (!isCurrentProject(generation)) return false;
    await selectGenerator(studio.generatorId, generation);
    if (!isCurrentProject(generation)) return false;
    await restoreGeneratorLayer(studio.selectedLayer);
    if (!isCurrentProject(generation)) return false;
    await refreshVersions(generation);
    if (!isCurrentProject(generation)) return false;
    return true;
  } catch (error) {
    if (!isCurrentProject(generation)) return false;
    throw error;
  }
}

// Reload everything for a freshly created/opened project. Transient state is
// cleared *before* boot so a failed load leaves nothing from the old project
// on screen.
export async function switchProject(
  payload: ProjectPayload,
  generation = beginProjectGeneration(),
) {
  if (!isCurrentProject(generation)) return false;
  applyProject(payload);
  studio.previewSvg = null;
  studio.stats = null;
  studio.plotProgress = null;
  studio.plotEstimate = null;
  plotPlayback.reset();
  studio.processing = false;
  studio.plotting = false;
  studio.progress = 0;
  studio.status = "Idle";
  studio.regionDraftMask = null;
  studio.regionDraftBbox = null;
  studio.regionPositivePoints = [];
  studio.regionNegativePoints = [];
  studio.regionSelecting = false;
  studio.regionPredicting = false;
  studio.maskMode = null;
  studio.maskEdit = false;
  studio.layerStyleOpen = false;
  studio.cavalryPrompt = null;
  try {
    return await boot(generation);
  } catch (error) {
    // Reported, never rethrown: a switch is a user action with nowhere to
    // propagate to, and the caller has already dropped the old project.
    if (isCurrentProject(generation)) reportBootError(error);
    return false;
  }
}

// The three entry points that can change which project is open return the
// error message on failure and null on success. The project browser shows it
// on the grid — a create/open/delete refused with 409 because a plot is
// running is an answer to what the user just clicked, not background status.

export async function newProject(name: string) {
  const generation = beginProjectGeneration();
  try {
    const payload = await jpost<ProjectPayload>("/api/projects", { name });
    if (!isCurrentProject(generation)) return null;
    await switchProject(payload, generation);
    return null;
  } catch (error) {
    if (!isCurrentProject(generation)) return null;
    return reportBootError(error, "Could not create project");
  }
}

export async function openProject(id: string) {
  if (id === studio.currentProject?.id) return null;
  const generation = beginProjectGeneration();
  try {
    const payload = await jpost<ProjectPayload>(`/api/projects/${id}/open`);
    if (!isCurrentProject(generation)) return null;
    await switchProject(payload, generation);
    return null;
  } catch (error) {
    if (!isCurrentProject(generation)) return null;
    return reportBootError(error, "Could not open project");
  }
}

/** Re-read the project list, e.g. when the browser opens. */
export async function refreshProjects() {
  applyProject(await jget<ProjectPayload>("/api/projects"));
}

export async function renameProject(id: string, name: string) {
  applyProject(await jpost<ProjectPayload>(`/api/projects/${id}`, { name }, "PATCH"));
}

export async function deleteProject(id: string) {
  // Deleting a project that is not open changes nothing about the current one,
  // so only that case pays for a full reload. Rebooting unconditionally meant
  // clearing away the user's in-progress work to delete something else.
  const wasCurrent = id === studio.currentProject?.id;
  const generation = beginProjectGeneration();
  try {
    const payload = await jpost<ProjectPayload>(
      `/api/projects/${id}`,
      undefined,
      "DELETE",
    );
    if (!isCurrentProject(generation)) return null;
    if (wasCurrent) await switchProject(payload, generation);
    else applyProject(payload);
    return null;
  } catch (error) {
    if (!isCurrentProject(generation)) return null;
    return reportBootError(error, "Could not delete project");
  }
}
