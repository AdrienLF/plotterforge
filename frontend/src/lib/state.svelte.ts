import type {
  AreaT,
  CompositionLayerT,
  CompositionT,
  DrawingSetT,
  FieldMaskT,
  Param,
  PlacementMm,
  PenChange,
  PlotEstimate,
  PlotJob,
  PlotProgress,
  PfmInfo,
  RegionT,
  Stats,
  VersionT,
} from "./types";
import type { ProjectSummary } from "./generated/contracts";

// Single runes-based store shared across the app.
class Studio {
  // image
  imageUrl = $state<string | null>(null);
  imageName = $state("");
  imageW = $state(0);
  imageH = $state(0);

  // backend
  backend = $state("…");

  // projects
  projects = $state<ProjectSummary[]>([]);
  currentProject = $state<{ id: string; name: string } | null>(null);
  projectBrowserOpen = $state(false);
  projectBrowserCreate = $state(false); // open the browser straight into "name it"

  // path finding
  pfms = $state<PfmInfo[]>([]);
  pfmId = $state("voronoi_stippling");
  schema = $state<Param[]>([]);
  params = $state<Record<string, any>>({});

  // generate step
  generators = $state<{ id: string; name: string }[]>([]);
  generatorId = $state("spokes_and_circles");
  genSchema = $state<Param[]>([]);
  genParams = $state<Record<string, any>>({});
  generatorEditor = $state<string | null>(null);
  generatorDefaults = $state<Record<string, any>>({});
  generatorShapeTypes = $state<string[]>([]);
  autoRedraw = $state(true);

  // drawing area
  area = $state<AreaT | null>(null);
  presets = $state<Record<string, [number, number]>>({});

  // composition
  composition = $state<CompositionT>({
    page: { width: 297, height: 420, units: "mm" },
    selected_layer_id: null,
    layers: [],
  });
  showLayerBounds = $state(true);
  showGuides = $state(true);
  // Render pen stroke width + flat-nib calligraphy in the preview. Off = every
  // stroke drawn as a uniform thin line (raw centerline geometry).
  showPenPreview = $state(true);
  layerStyleOpen = $state(false);
  layerStyleSchema = $state<Param[]>([]);
  // Active mask-drawing tool (composition step). null = not drawing.
  maskMode = $state<null | "rect" | "ellipse" | "pen">(null);
  // When true, on-canvas handles edit the selected layer's mask instead of
  // scaling the layer.
  maskEdit = $state(false);

  // source-image AI regions
  regions = $state<RegionT[]>([]);
  selectedRegionId = $state<string | null>(null);
  regionDraftMask = $state<string | null>(null);
  regionDraftBbox = $state<{ x: number; y: number; width: number; height: number } | null>(null);
  regionPositivePoints = $state<{ x: number; y: number }[]>([]);
  regionNegativePoints = $state<{ x: number; y: number }[]>([]);
  regionSelecting = $state(false);
  regionPredicting = $state(false);
  segmentationStatus = $state<Record<string, any> | null>(null);

  // painted field masks (grayscale rasters driving spatial parameter fields)
  fieldMasks = $state<FieldMaskT[]>([]);
  // Field-mask painting mode (Viewport canvas overlay). null = not painting.
  fieldPaint = $state<null | { brush: number; value: number; name: string }>(null);
  // The overlay owns the paint canvas, but the toolbar acting on it is mounted
  // outside the viewport's transformed subtree (see FieldPaintBar), so they
  // meet here rather than through props.
  fieldPaintCanvas = $state<HTMLCanvasElement | null>(null);
  // Guided tutorial (Tour.svelte). null = inactive, else current step index.
  tourStep = $state<number | null>(null);

  // pens
  drawingSet = $state<DrawingSetT | null>(null);
  libraries = $state<string[]>([]);

  // versions
  versions = $state<VersionT[]>([]);

  // active workspace step
  step = $state<"composition" | "generate" | "plot">("composition");

  // plotter / machine
  settings = $state<Record<string, any> | null>(null);
  machineStatus = $state("");
  placement = $state<PlacementMm>({ x: 0, y: 0 });
  plotEstimate = $state<PlotEstimate | null>(null);
  plotJob = $state<PlotJob | null>(null);
  plotProgress = $state<PlotProgress | null>(null);
  plotterTab = $state("estimate");
  penChange = $state<PenChange | null>(null);
  cavalryPrompt = $state<{ session: string; layer_id: string | null; layer_name: string | null } | null>(null);

  // preview + status
  previewSvg = $state<string | null>(null);
  stats = $state<Stats | null>(null);
  status = $state("Idle");
  // Set when a Cavalry layer is re-armed with no buffered frame; the next live
  // frame clears it and confirms "synced".
  cavalryAwaitingSync = $state(false);
  // Cavalry session ids that posted a frame recently — drives the LIVE badge so
  // it only shows for a layer actually receiving (not a stale/persisted flag).
  cavalryConnectedSessions = $state<Set<string>>(new Set());
  progress = $state(0);
  processing = $state(false);
  plotting = $state(false);
  exporting = $state(false);
  log = $state<string[]>([]);

  pfmName = $derived(
    this.pfms.find((p) => p.id === this.pfmId)?.name ?? this.pfmId,
  );
  selectedLayer = $derived<CompositionLayerT | null>(
    this.composition.layers.find((layer) => layer.id === this.composition.selected_layer_id) ??
      this.composition.layers.at(-1) ??
      null,
  );
  selectedRegion = $derived<RegionT | null>(
    this.regions.find((region) => region.id === this.selectedRegionId) ?? null,
  );
  hasVisibleLayers = $derived(this.composition.layers.some((layer) => layer.visible));
}

export const studio = new Studio();

export function pushLog(msg: string) {
  const t = new Date().toLocaleTimeString();
  studio.log = [...studio.log.slice(-200), `${t}  ${msg}`];
}

// Surface a failure with a human/LLM-useful message instead of a bare "Error".
// Sets the status line to "<context>: <detail>" and logs it. `context` should
// describe the action (e.g. "Layer pathfinding error").
export function reportError(context: string, error: unknown): string {
  const detail = error instanceof Error ? error.message : String(error ?? "");
  const text = detail && detail !== context ? `${context}: ${detail}` : context || "Error";
  studio.status = text;
  pushLog("⚠ " + text);
  return text;
}
