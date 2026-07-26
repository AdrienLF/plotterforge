"""Typed JSON contracts at the Flask/browser boundary.

These are deliberately ``TypedDict`` and ``TypeAlias`` definitions rather than
runtime validation models. PlotterForge owns both ends of its local API, so the
valuable guarantee is that Python producers and generated TypeScript consumers
share field names and optionality without adding a second serialization system.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypeAlias, TypedDict


class Point(TypedDict):
    x: float
    y: float


class BoundingBox(TypedDict):
    x: float
    y: float
    width: float
    height: float


class CropRect(BoundingBox):
    pass


class RectMask(TypedDict):
    type: Literal["rect"]
    x: float
    y: float
    width: float
    height: float


class EllipseMask(TypedDict):
    type: Literal["ellipse"]
    cx: float
    cy: float
    rx: float
    ry: float


class PathMask(TypedDict):
    type: Literal["path"]
    d: str


MaskShape: TypeAlias = RectMask | EllipseMask | PathMask


class CompositionPage(TypedDict):
    width: float
    height: float
    units: Literal["mm"]


class LayerSource(TypedDict):
    generator_id: NotRequired[str]
    generated: NotRequired[bool]
    params: NotRequired[dict[str, Any]]
    pfm_id: NotRequired[str]
    bridge: NotRequired[str]
    live: NotRequired[bool]
    session: NotRequired[str | None]
    filename: NotRequired[str]
    natural_width: NotRequired[int]
    natural_height: NotRequired[int]


class PathfindingStyle(TypedDict):
    enabled: bool
    pfm_id: str
    params: dict[str, Any]
    status: Literal["clean", "stale", "generating", "error"]
    error: NotRequired[str]
    cache: NotRequired[dict[str, Any]]


class CompositionLayer(TypedDict):
    id: str
    name: str
    kind: Literal["generate", "pathfinding", "svg", "raster"]
    visible: bool
    x: float
    y: float
    width: float
    height: float
    svg: str
    svg_path: str
    source: LayerSource
    crop: CropRect | None
    mask: MaskShape | None
    scale: float
    rotation: float
    image_path: str
    region_id: str | None
    display_mode: Literal["raster", "pathfinding", "both"]
    occlude_below: bool
    occlusion_mode: Literal["mask", "strokes"]
    pathfinding_style: PathfindingStyle
    occlusion_mask: MaskShape | None


class Composition(TypedDict):
    page: CompositionPage
    selected_layer_id: str | None
    layers: list[CompositionLayer]


class CompositionPayload(TypedDict):
    composition: NotRequired[Composition]
    svg: NotRequired[str | None]
    ok: NotRequired[bool]
    undone: NotRequired[str]


class ProjectSummary(TypedDict):
    id: str
    name: str
    mtime: float  # manifest mtime, epoch seconds — the browser's "Modified"


class CurrentProject(ProjectSummary):
    image_name: str
    image_url: str | None
    image_width: int
    image_height: int
    selected_region_id: str | None


class ProjectPayload(TypedDict):
    current: CurrentProject
    projects: list[ProjectSummary]
    ok: NotRequired[bool]


class PlotPen(TypedDict):
    name: str
    colour: str
    shapes: int


class PlotJobPen(TypedDict):
    name: str
    colour: str
    shapes: NotRequired[int]


class PlotJob(TypedDict):
    exists: bool
    resumable: bool
    id: NotRequired[str | None]
    created_at: NotRequired[float | None]
    updated_at: NotRequired[float | None]
    status: NotRequired[str]
    copies: NotRequired[int]
    next_copy: NotRequired[int]
    next_pen: NotRequired[int]
    next_path: NotRequired[int]
    pens: NotRequired[list[PlotJobPen] | None]
    total_paths: NotRequired[int]
    total_shapes: NotRequired[int]
    total_segments: NotRequired[int]
    completed_shapes: NotRequired[int]
    completed_segments: NotRequired[int]
    shapes_remaining: NotRequired[int]
    segments_remaining: NotRequired[int]
    progress_fraction: NotRequired[float]


class PlotEstimateBreakdown(TypedDict):
    draw_seconds: float
    travel_seconds: float
    pen_seconds: float
    pen_move_seconds: float
    pen_delay_seconds: float
    copy_delay_seconds: float


class PlotEstimate(TypedDict):
    ok: bool
    paths: int
    segments: int
    copies: int
    total_segments: int
    draw_distance_mm: float
    travel_distance_mm: float
    total_distance_mm: float
    pen_cycles: int
    estimated_seconds: float
    breakdown: PlotEstimateBreakdown


class PlotProgress(TypedDict):
    done: int
    total: int
    segments_remaining: int
    shapes_done: int
    shapes_total: int
    shapes_remaining: int
    elapsed_seconds: float
    remaining_seconds: float | None
    progress_fraction: float


class Region(TypedDict):
    id: str
    name: str
    mask_path: str
    source_layer_id: str
    bbox_px: BoundingBox | None
    positive_points: list[Point]
    negative_points: list[Point]
    created_at: float
    updated_at: float
    preview_path: str


class RegionsPayload(TypedDict):
    regions: list[Region]
    selected_region_id: str | None
    region: NotRequired[Region]
    ok: NotRequired[bool]


class FieldMask(TypedDict):
    id: str
    name: str


class FieldMasksPayload(TypedDict):
    field_masks: list[FieldMask]


class SegmentationStatus(TypedDict):
    available: bool
    setup_state: str
    auto_setup: NotRequired[bool]
    model: NotRequired[str]
    error: NotRequired[str]
    progress: NotRequired[float]


class PingEvent(TypedDict):
    t: Literal["ping"]


class LogEvent(TypedDict):
    t: Literal["log"]
    msg: str


class CavalryEvent(TypedDict):
    t: Literal["cavalry"]
    session: NotRequired[str]


class CavalrySessionEvent(TypedDict):
    t: Literal["cavalry_session"]
    session: str
    layer_id: str | None
    layer_name: str | None


class PlotStateEvent(TypedDict):
    t: Literal["state"]
    state: Literal[
        "idle",
        "parsing",
        "homing",
        "plotting",
        "pen_change",
        "done",
        "error",
    ]
    name: NotRequired[str]
    colour: NotRequired[str]
    pen_index: NotRequired[int]
    pen_total: NotRequired[int]
    copy_index: NotRequired[int]
    copies: NotRequired[int]
    reason: NotRequired[str]
    done: NotRequired[int]
    total: NotRequired[int]
    shapes_done: NotRequired[int]
    shapes_total: NotRequired[int]
    estimated_seconds: NotRequired[float | None]


class ProgressEvent(TypedDict):
    t: Literal["progress"]
    phase: NotRequired[Literal["plotting", "pathfinding", "export"]]
    frac: NotRequired[float]
    stage: NotRequired[str]
    done: NotRequired[int]
    total: NotRequired[int]
    segments_remaining: NotRequired[int]
    shapes_done: NotRequired[int]
    shapes_total: NotRequired[int]
    shapes_remaining: NotRequired[int]
    elapsed_seconds: NotRequired[float]
    remaining_seconds: NotRequired[float | None]
    progress_fraction: NotRequired[float]


class ErrorEvent(TypedDict):
    t: Literal["error"]
    msg: str


class ProcRunningEvent(TypedDict):
    t: Literal["proc"]
    state: Literal["running"]


class ProcProgressEvent(TypedDict):
    t: Literal["proc"]
    state: Literal["progress"]
    frac: float
    stage: str


class PenStat(TypedDict):
    name: str
    colour: str
    count: int


class ProcDoneEvent(TypedDict):
    t: Literal["proc"]
    state: Literal["done"]
    svg: str
    composition: NotRequired[Composition]
    total: int
    length_mm: float
    backend: str
    per_pen: list[PenStat]


class ProcErrorEvent(TypedDict):
    t: Literal["proc"]
    state: Literal["error"]
    msg: str


ProcEvent: TypeAlias = (
    ProcRunningEvent | ProcProgressEvent | ProcDoneEvent | ProcErrorEvent
)


SseEvent: TypeAlias = (
    PingEvent
    | LogEvent
    | CavalryEvent
    | CavalrySessionEvent
    | PlotStateEvent
    | ProgressEvent
    | ErrorEvent
    | ProcEvent
)


# Stable declaration order for the generator. Helpers used only as pieces still
# belong here because generated interfaces refer to them by name.
TS_EXPORTS = [
    "Point",
    "BoundingBox",
    "CropRect",
    "RectMask",
    "EllipseMask",
    "PathMask",
    "MaskShape",
    "CompositionPage",
    "LayerSource",
    "PathfindingStyle",
    "CompositionLayer",
    "Composition",
    "CompositionPayload",
    "ProjectSummary",
    "CurrentProject",
    "ProjectPayload",
    "PlotPen",
    "PlotJobPen",
    "PlotJob",
    "PlotEstimateBreakdown",
    "PlotEstimate",
    "PlotProgress",
    "Region",
    "RegionsPayload",
    "FieldMask",
    "FieldMasksPayload",
    "SegmentationStatus",
    "PingEvent",
    "LogEvent",
    "CavalryEvent",
    "CavalrySessionEvent",
    "PlotStateEvent",
    "ProgressEvent",
    "ErrorEvent",
    "ProcRunningEvent",
    "ProcProgressEvent",
    "PenStat",
    "ProcDoneEvent",
    "ProcErrorEvent",
    "ProcEvent",
    "SseEvent",
]
