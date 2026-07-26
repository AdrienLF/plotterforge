<script lang="ts">
  import { api } from "../lib/api";
  import {
    A4_PORTRAIT,
    alignPlacement,
    snapPlacement,
    type AlignMode,
  } from "../lib/placement";
  import { plotPlayback } from "../lib/plotPlayback.svelte";
  import { anchorOffset, effectiveBounds } from "../lib/sceneGeometry";
  import { studio } from "../lib/state.svelte";
  import {
    clientToPage,
    fitViewport,
    zoomAt,
    type SourceRect,
  } from "../lib/viewportTransform";
  import LayerScene from "./viewport/LayerScene.svelte";
  import MaskEditor from "./viewport/MaskEditor.svelte";
  import PlotPlaybackOverlay from "./viewport/PlotPlaybackOverlay.svelte";
  import SourceOverlay from "./viewport/SourceOverlay.svelte";

  const PX_PER_MM = 2.4;

  let zoom = $state(1);
  let tx = $state(0);
  let ty = $state(0);
  let viewportWidth = $state(0);
  let viewportHeight = $state(0);
  let panning = false;
  let panX = 0;
  let panY = 0;
  let pageElement: HTMLDivElement;
  let fitted = false;

  let placing = $state(false);
  let placementPointer: HTMLElement | null = null;
  let placementLayerId: string | null = null;
  let placementStart = { x: 0, y: 0 };
  let placementOrigin = { x: 0, y: 0 };
  let snapGuideX = $state<number | null>(null);
  let snapGuideY = $state<number | null>(null);

  const areaColours = $derived({
    bg: studio.area?.background_colour ?? "#202020",
    canvas: studio.area?.canvas_colour ?? "#ffffff",
  });

  // Project.sync_page_from_area makes composition.page the canonical page size.
  const page = $derived.by(() => ({
    w: Number(studio.composition.page.width) || 297,
    h: Number(studio.composition.page.height) || 420,
    bg: areaColours.bg,
    canvas: areaColours.canvas,
  }));
  const selectedLayer = $derived(studio.selectedLayer);
  const previewActive = $derived(studio.step === "plot" && plotPlayback.loaded);
  const drawingSize = $derived.by(() => {
    if (!selectedLayer) return { w: page.w, h: page.h };
    const bounds = effectiveBounds(selectedLayer);
    return { w: bounds.width, h: bounds.height };
  });
  const a4Guide = $derived.by(() => ({
    w: Math.min(A4_PORTRAIT.w, page.w),
    h: Math.min(A4_PORTRAIT.h, page.h),
  }));
  const sourceMode = $derived(
    !!studio.imageUrl &&
      (studio.regionSelecting || !!studio.fieldPaint),
  );
  const sourceRect = $derived.by<SourceRect>(() => {
    const imageWidth = studio.imageW || page.w;
    const imageHeight = studio.imageH || page.h;
    const scale = Math.min(page.w / imageWidth, page.h / imageHeight);
    const width = imageWidth * scale;
    const height = imageHeight * scale;
    return {
      x: (page.w - width) / 2,
      y: (page.h - height) / 2,
      w: width,
      h: height,
      scale,
    };
  });

  export function fit() {
    const transform = fitViewport(
      { w: viewportWidth, h: viewportHeight },
      page,
      PX_PER_MM,
    );
    zoom = transform.zoom;
    tx = transform.tx;
    ty = transform.ty;
  }

  $effect(() => {
    if (!fitted && viewportWidth && viewportHeight) {
      fitted = true;
      fit();
    }
  });

  function onWheel(event: WheelEvent) {
    event.preventDefault();
    const transform = zoomAt(
      { zoom, tx, ty },
      { x: event.offsetX, y: event.offsetY },
      event.deltaY,
    );
    zoom = transform.zoom;
    tx = transform.tx;
    ty = transform.ty;
  }

  function onPointerDown(event: PointerEvent) {
    if (placing) return;
    panning = true;
    panX = event.clientX;
    panY = event.clientY;
    (event.target as HTMLElement).setPointerCapture(event.pointerId);
  }

  function onPointerMove(event: PointerEvent) {
    if (placing) {
      movePlacement(event);
      return;
    }
    if (!panning) return;
    tx += event.clientX - panX;
    ty += event.clientY - panY;
    panX = event.clientX;
    panY = event.clientY;
  }

  function onPointerUp(event: PointerEvent) {
    if (placing) {
      finishPlacement(event);
      return;
    }
    panning = false;
    (event.target as HTMLElement).releasePointerCapture?.(event.pointerId);
  }

  function pointerToPage(event: PointerEvent) {
    return clientToPage(
      { x: event.clientX, y: event.clientY },
      pageElement.getBoundingClientRect(),
      page,
    );
  }

  function startPlacement(event: PointerEvent, layerId: string) {
    const layer = studio.composition.layers.find((candidate) => candidate.id === layerId);
    if (!layer) return;
    event.preventDefault();
    event.stopPropagation();
    if (studio.composition.selected_layer_id !== layerId) {
      studio.composition.selected_layer_id = layerId;
      void api.selectLayer(layerId);
    }
    if (studio.step === "plot" || studio.regionSelecting) return;
    placing = true;
    placementLayerId = layerId;
    placementPointer = event.currentTarget as HTMLElement;
    placementPointer.setPointerCapture(event.pointerId);
    placementStart = pointerToPage(event);
    const offset = anchorOffset(layer);
    placementOrigin = { x: layer.x + offset.x, y: layer.y + offset.y };
  }

  function movePlacement(event: PointerEvent) {
    if (!placementLayerId) return;
    const layer = studio.composition.layers.find(
      (candidate) => candidate.id === placementLayerId,
    );
    if (!layer) return;
    const point = pointerToPage(event);
    const offset = anchorOffset(layer);
    const raw = {
      x: placementOrigin.x + point.x - placementStart.x,
      y: placementOrigin.y + point.y - placementStart.y,
    };
    const snapped = snapPlacement(raw, drawingSize, page, A4_PORTRAIT, 4, false);
    layer.x = round1(snapped.x - offset.x);
    layer.y = round1(snapped.y - offset.y);
    snapGuideX = snapped.guideX;
    snapGuideY = snapped.guideY;
  }

  function finishPlacement(event: PointerEvent) {
    const layer = placementLayerId
      ? studio.composition.layers.find(
          (candidate) => candidate.id === placementLayerId,
        )
      : null;
    placing = false;
    placementLayerId = null;
    snapGuideX = null;
    snapGuideY = null;
    placementPointer?.releasePointerCapture?.(event.pointerId);
    placementPointer = null;
    if (layer) void api.patchLayer(layer.id, { x: layer.x, y: layer.y });
  }

  export function align(mode: AlignMode) {
    const layer = selectedLayer;
    if (!layer) return;
    const offset = anchorOffset(layer);
    const aligned = alignPlacement(
      mode,
      { x: layer.x + offset.x, y: layer.y + offset.y },
      drawingSize,
      page,
      false,
    );
    layer.x = round1(aligned.x - offset.x);
    layer.y = round1(aligned.y - offset.y);
    void api.patchLayer(layer.id, { x: layer.x, y: layer.y });
  }

  function round1(value: number) {
    return Math.round(value * 10) / 10;
  }
</script>

<div
  class="viewport"
  style:background={page.bg}
  bind:clientWidth={viewportWidth}
  bind:clientHeight={viewportHeight}
  onwheel={onWheel}
  onpointerdown={onPointerDown}
  onpointermove={onPointerMove}
  onpointerup={onPointerUp}
  role="presentation"
>
  <div class="stage" style:transform={`translate(${tx}px, ${ty}px) scale(${zoom})`}>
    <div
      bind:this={pageElement}
      class="page"
      class:placing
      style:width={`${page.w * PX_PER_MM}px`}
      style:height={`${page.h * PX_PER_MM}px`}
      style:background={page.canvas}
    >
      {#if sourceMode}
        <SourceOverlay
          {sourceRect}
          pxPerMm={PX_PER_MM}
          toPage={pointerToPage}
        />
      {:else if studio.composition.layers.length}
        {#if studio.showGuides}
          <div
            class="guide a4"
            style:width={`${a4Guide.w * PX_PER_MM}px`}
            style:height={`${a4Guide.h * PX_PER_MM}px`}
          >
            <div class="mid-v"></div>
            <div class="mid-h"></div>
          </div>
          <div class="sheet-mid-v"></div>
          <div class="sheet-mid-h"></div>
        {/if}
        {#if snapGuideX !== null}
          <div class="snap-v" style:left={`${snapGuideX * PX_PER_MM}px`}></div>
        {/if}
        {#if snapGuideY !== null}
          <div class="snap-h" style:top={`${snapGuideY * PX_PER_MM}px`}></div>
        {/if}

        <LayerScene
          {page}
          pxPerMm={PX_PER_MM}
          {previewActive}
          onLayerPointerDown={startPlacement}
        />
        <MaskEditor
          {page}
          pxPerMm={PX_PER_MM}
          {zoom}
          toPage={pointerToPage}
        />

        {#if previewActive}
          <PlotPlaybackOverlay {page} pxPerMm={PX_PER_MM} />
        {/if}
      {:else}
        <div class="placeholder">
          {studio.imageUrl ? "Add or import a layer to begin" : "Import an image to begin"}
        </div>
      {/if}
    </div>
  </div>

  {#if studio.processing}
    <div class="busy">Processing… {Math.round(studio.progress * 100)}%</div>
  {/if}
</div>

<style>
  .viewport {
    position: relative;
    width: 100%;
    height: 100%;
    overflow: hidden;
    cursor: grab;
  }
  .viewport:active {
    cursor: grabbing;
  }
  .stage {
    position: absolute;
    top: 0;
    left: 0;
    transform-origin: 0 0;
  }
  .page {
    position: relative;
    /* Artwork remains visible off-page while editing; export owns clipping. */
    overflow: visible;
    box-shadow: 0 0 0 1px #000, 0 8px 40px rgba(0, 0, 0, 0.5);
  }
  .page.placing {
    cursor: grabbing;
  }
  .guide,
  .sheet-mid-v,
  .sheet-mid-h,
  .snap-v,
  .snap-h {
    pointer-events: none;
    position: absolute;
  }
  .guide.a4 {
    border: 1px dashed rgba(46, 133, 255, 0.75);
    box-sizing: border-box;
    left: 0;
    top: 0;
  }
  .mid-v,
  .mid-h {
    position: absolute;
    background: rgba(46, 133, 255, 0.45);
  }
  .mid-v {
    bottom: 0;
    left: 50%;
    top: 0;
    width: 1px;
  }
  .mid-h {
    height: 1px;
    left: 0;
    right: 0;
    top: 50%;
  }
  .sheet-mid-v {
    background: rgba(0, 0, 0, 0.18);
    bottom: 0;
    left: 50%;
    top: 0;
    width: 1px;
  }
  .sheet-mid-h {
    background: rgba(0, 0, 0, 0.18);
    height: 1px;
    left: 0;
    right: 0;
    top: 50%;
  }
  .snap-v {
    background: var(--accent);
    bottom: 0;
    top: 0;
    width: 1px;
    z-index: 5;
  }
  .snap-h {
    background: var(--accent);
    height: 1px;
    left: 0;
    right: 0;
    z-index: 5;
  }
  .placeholder {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    color: #999;
  }
  .busy {
    position: absolute;
    bottom: 12px;
    left: 12px;
    background: rgba(0, 0, 0, 0.6);
    padding: 5px 10px;
    border-radius: 4px;
    font-size: 12px;
  }
</style>
