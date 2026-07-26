// The browser's whole view of the server, assembled from one module per area
// under lib/api/ — the same areas the Flask blueprints are split into.
//
// It was a single 1080-line file built around one `api` object whose methods
// called each other through `this`, so nothing could be imported, tested or
// even located without reading the whole thing. The modules below export plain
// functions with explicit imports between them; this file only names the
// public surface, so every existing `api.foo()` call site is unchanged.

import * as artifacts from "./api/artifacts";
import * as composition from "./api/composition";
import * as generators from "./api/generators";
import * as pathfinding from "./api/pathfinding";
import * as plotting from "./api/plotting";
import * as projects from "./api/projects";
import * as regions from "./api/regions";

export { connectStream } from "./api/stream";

export const api = {
  // projects
  invalidateProjectWork: projects.invalidateProjectWork,
  boot: projects.boot,
  applyProject: projects.applyProject,
  switchProject: projects.switchProject,
  newProject: projects.newProject,
  openProject: projects.openProject,
  refreshProjects: projects.refreshProjects,
  renameProject: projects.renameProject,
  deleteProject: projects.deleteProject,

  // composition
  applyComposition: composition.applyComposition,
  refreshComposition: composition.refreshComposition,
  patchLayer: composition.patchLayer,
  cropToContent: composition.cropToContent,
  clearCrop: composition.clearCrop,
  setMask: composition.setMask,
  clearMask: composition.clearMask,
  selectLayer: composition.selectLayer,
  newLayer: composition.newLayer,
  addGeneratorLayer: composition.addGeneratorLayer,
  addPathfindingLayer: composition.addPathfindingLayer,
  addCavalryLayer: composition.addCavalryLayer,
  cavalrySession: composition.cavalrySession,
  cavalryReconnect: composition.cavalryReconnect,
  duplicateLayer: composition.duplicateLayer,
  deleteLayer: composition.deleteLayer,
  undoComposition: composition.undoComposition,
  moveLayer: composition.moveLayer,
  uploadSvg: composition.uploadSvg,

  // generators
  selectGenerator: generators.selectGenerator,
  restoreGeneratorLayer: generators.restoreGeneratorLayer,
  generate: generators.generate,
  requestGenerate: generators.requestGenerate,

  // path finding
  selectPfm: pathfinding.selectPfm,
  loadLayerStyleSchema: pathfinding.loadLayerStyleSchema,
  patchLayerStyle: pathfinding.patchLayerStyle,
  generateLayerPathfinding: pathfinding.generateLayerPathfinding,

  // regions, field masks and the source image
  applyRegions: regions.applyRegions,
  clearRegionDraft: regions.clearRegionDraft,
  selectRegion: regions.selectRegion,
  setSamModel: regions.setSamModel,
  watchSamSetup: regions.watchSamSetup,
  predictRegion: regions.predictRegion,
  saveRegion: regions.saveRegion,
  renameRegion: regions.renameRegion,
  deleteRegion: regions.deleteRegion,
  createFieldMask: regions.createFieldMask,
  deleteFieldMask: regions.deleteFieldMask,
  renameFieldMask: regions.renameFieldMask,
  uploadImage: regions.uploadImage,

  // project settings, versions and export
  saveArea: artifacts.saveArea,
  savePens: artifacts.savePens,
  loadLibrary: artifacts.loadLibrary,
  uploadShapeSvg: artifacts.uploadShapeSvg,
  refreshVersions: artifacts.refreshVersions,
  saveVersion: artifacts.saveVersion,
  deleteVersion: artifacts.deleteVersion,
  rateVersion: artifacts.rateVersion,
  moveVersion: artifacts.moveVersion,
  clearVersions: artifacts.clearVersions,
  loadVersion: artifacts.loadVersion,
  exportUrl: artifacts.exportUrl,
  exportSvg: artifacts.exportSvg,
  cancelExport: artifacts.cancelExport,

  // plotting and the machine
  plot: plotting.plot,
  resumePlot: plotting.resumePlot,
  stop: plotting.stop,
  saveSettings: plotting.saveSettings,
  refreshEstimate: plotting.refreshEstimate,
  fetchPlotPreview: plotting.fetchPlotPreview,
  refreshPlotJob: plotting.refreshPlotJob,
  discardPlotJob: plotting.discardPlotJob,
  plotPens: plotting.plotPens,
  confirmPen: plotting.confirmPen,
  savePlacement: plotting.savePlacement,
  manual: plotting.manual,
};
