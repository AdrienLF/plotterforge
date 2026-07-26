import type {
  Composition as CompositionContract,
  CompositionLayer as CompositionLayerContract,
  CropRect as CropRectContract,
  FieldMask as FieldMaskContract,
  MaskShape as MaskShapeContract,
  PathfindingStyle as PathfindingStyleContract,
  PlotEstimate as PlotEstimateContract,
  PlotJob as PlotJobContract,
  PlotPen as PlotPenContract,
  PlotProgress as PlotProgressContract,
  Region as RegionContract,
} from "./generated/contracts";

export type FieldMaskT = FieldMaskContract;
export type RegionT = RegionContract;
export type CropRect = CropRectContract;
export type MaskShape = MaskShapeContract;
export type LayerDisplayMode = CompositionLayerContract["display_mode"];
export type PathfindingStyleT = PathfindingStyleContract;
export type CompositionLayerT = CompositionLayerContract;
export type CompositionT = CompositionContract;
export type PlotEstimate = PlotEstimateContract;
export type PlotProgress = PlotProgressContract;
export type PlotPen = PlotPenContract;
export type PlotJob = PlotJobContract;

export interface Param {
  name: string;
  type: "float" | "int" | "bool" | "enum" | "angle" | "color";
  default: any;
  label: string;
  group: string;
  min: number | null;
  max: number | null;
  step: number | null;
  choices: string[] | null;
  help: string;
  bindable?: boolean;
}

export interface FieldLayer {
  type: "luminance" | "gradient_mag" | "edge_distance" | "noise" | "radial" | "linear" | "paint";
  weight: number;
  scale?: number;
  octaves?: number;
  seed?: number;
  cx?: number;
  cy?: number;
  inner?: number;
  outer?: number;
  angle?: number;
  paint_id?: string;
}

export interface FieldBinding {
  kind: "scalar" | "orientation";
  out_min: number;
  out_max: number;
  invert: boolean;
  gamma: number;
  layers: FieldLayer[];
}

export interface ShapeLayerT {
  id: string;
  enabled: boolean;
  type: "circle" | "polygon" | "star" | "diamond" | "cross" | "spiral" | "wave";
  scale: number;
  rotation: number;
  offset_x: number;
  offset_y: number;
  repeat_count: number;
  repeat_scale: number;
  repeat_rotation: number;
  segments: number;
  sides: number;
  points: number;
  inner_ratio: number;
  aspect: number;
  arm_width: number;
  turns: number;
  cycles: number;
  amplitude: number;
}

export interface PfmInfo {
  id: string;
  name: string;
  family: string;
  style: string;
}

export interface Pen {
  name: string;
  type: string;
  colour: string;
  weight: number;
  stroke_mm: number;
  enabled: boolean;
  nib_shape: "round" | "flat";
  start_angle_deg: number;
}

export interface DrawingSetT {
  pens: Pen[];
  distribution_type: string;
  distribution_order: string;
}

export interface AreaT {
  use_original_sizing: boolean;
  units: string;
  width: number;
  height: number;
  orientation: string;
  pad_left: number;
  pad_right: number;
  pad_top: number;
  pad_bottom: number;
  scaling_mode: string;
  rescale_to_pen_width: boolean;
  rescale_mode: string;
  pen_width_mm: number;
  canvas_colour: string;
  background_colour: string;
  clipping: string;
}

export interface VersionT {
  id: string;
  name: string;
  pfm_id: string;
  rating: number;
  notes: string;
  timestamp: number;
  thumbnail: string;
}

export interface SegmentationPromptT {
  positive_points: { x: number; y: number }[];
  negative_points: { x: number; y: number }[];
}

export interface Stats {
  total: number;
  length_mm: number;
  backend: string;
  per_pen: { name: string; colour: string; count: number }[];
}

export interface PlacementMm {
  x: number;
  y: number;
}

export interface PlotPreviewPen {
  name: string;
  colour: string;
  paths: number[][];
}

export interface PlotPreview {
  ok: true;
  pens: PlotPreviewPen[];
}

// Emitted by the worker (state==='pen_change') when it blocks for a pen swap.
export interface PenChange {
  name: string;
  colour: string;
  pen_index: number;
  pen_total: number;
  copy_index: number;
  copies: number;
  reason: "swap" | "new_sheet" | string;
}
