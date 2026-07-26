<script lang="ts">
  import { api } from "../../lib/api";
  import { effectiveBounds } from "../../lib/sceneGeometry";
  import { studio } from "../../lib/state.svelte";
  import type { CompositionLayerT, MaskShape } from "../../lib/types";
  import type { ViewportPage } from "../../lib/viewportTransform";

  let {
    page,
    pxPerMm,
    zoom,
    toPage,
  }: {
    page: ViewportPage;
    pxPerMm: number;
    zoom: number;
    toPage: (event: PointerEvent) => { x: number; y: number };
  } = $props();

  type Point = { x: number; y: number };
  type Anchor = Point & { hx: number; hy: number };
  type Box = { x: number; y: number; w: number; h: number };
  type Handle = "nw" | "ne" | "se" | "sw";
  type EditKind = "move" | Handle;

  const selectedLayer = $derived(studio.selectedLayer);
  const handleMm = $derived(7 / (pxPerMm * zoom));
  const round3 = (value: number) => Math.round(value * 1000) / 1000;
  const inHandle = (anchor: Anchor) => ({
    x: 2 * anchor.x - anchor.hx,
    y: 2 * anchor.y - anchor.hy,
  });

  let draftStart = $state<Point | null>(null);
  let draftEnd = $state<Point | null>(null);
  let drawingMask = false;
  let penAnchors = $state<Anchor[]>([]);
  let penHover = $state<Point | null>(null);
  let penDragging = false;

  function maskDown(event: PointerEvent) {
    if (!selectedLayer) return;
    event.preventDefault();
    event.stopPropagation();
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    const point = toPage(event);
    if (studio.maskMode === "pen") {
      penDragging = true;
      penAnchors = [
        ...penAnchors,
        { x: point.x, y: point.y, hx: point.x, hy: point.y },
      ];
    } else {
      drawingMask = true;
      draftStart = point;
      draftEnd = point;
    }
  }

  function maskMove(event: PointerEvent) {
    if (!studio.maskMode) return;
    const point = toPage(event);
    if (studio.maskMode === "pen") {
      penHover = point;
      if (penDragging && penAnchors.length) {
        const anchor = penAnchors[penAnchors.length - 1];
        anchor.hx = point.x;
        anchor.hy = point.y;
      }
      return;
    }
    if (!drawingMask) return;
    if (event.shiftKey && draftStart) {
      const dx = point.x - draftStart.x;
      const dy = point.y - draftStart.y;
      const size = Math.max(Math.abs(dx), Math.abs(dy));
      draftEnd = {
        x: draftStart.x + (dx < 0 ? -size : size),
        y: draftStart.y + (dy < 0 ? -size : size),
      };
    } else {
      draftEnd = point;
    }
  }

  function maskUp(event: PointerEvent) {
    (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
    if (studio.maskMode === "pen") {
      penDragging = false;
      return;
    }
    if (!drawingMask) return;
    drawingMask = false;
    commitDragShape();
  }

  function commitDragShape() {
    const layer = selectedLayer;
    if (!layer || !draftStart || !draftEnd) {
      draftStart = draftEnd = null;
      return;
    }
    const scale = layer.scale || 1;
    const x = (Math.min(draftStart.x, draftEnd.x) - layer.x) / scale;
    const y = (Math.min(draftStart.y, draftEnd.y) - layer.y) / scale;
    const width = Math.abs(draftEnd.x - draftStart.x) / scale;
    const height = Math.abs(draftEnd.y - draftStart.y) / scale;
    draftStart = draftEnd = null;
    if (width < 0.5 || height < 0.5) {
      studio.maskMode = null;
      return;
    }
    const mask: MaskShape =
      studio.maskMode === "ellipse"
        ? {
            type: "ellipse",
            cx: x + width / 2,
            cy: y + height / 2,
            rx: width / 2,
            ry: height / 2,
          }
        : { type: "rect", x, y, width, height };
    studio.maskMode = null;
    void api.setMask(layer.id, mask);
  }

  function buildPenPath(anchors: Anchor[], layer: CompositionLayerT) {
    const scale = layer.scale || 1;
    const points = anchors.map((anchor) => ({
      x: (anchor.x - layer.x) / scale,
      y: (anchor.y - layer.y) / scale,
      hx: (anchor.hx - layer.x) / scale,
      hy: (anchor.hy - layer.y) / scale,
    }));
    let d = `M ${round3(points[0].x)} ${round3(points[0].y)}`;
    const segment = (a: (typeof points)[0], b: (typeof points)[0]) => {
      const incoming = inHandle(b);
      return ` C ${round3(a.hx)} ${round3(a.hy)} ${round3(incoming.x)} ${round3(incoming.y)} ${round3(b.x)} ${round3(b.y)}`;
    };
    for (let index = 1; index < points.length; index += 1) {
      d += segment(points[index - 1], points[index]);
    }
    return d + segment(points.at(-1)!, points[0]) + " Z";
  }

  function resetPen() {
    penAnchors = [];
    penHover = null;
    penDragging = false;
  }

  function finishPen() {
    const layer = selectedLayer;
    if (!layer || penAnchors.length < 2) {
      resetPen();
      return;
    }
    const d = buildPenPath(penAnchors, layer);
    resetPen();
    studio.maskMode = null;
    void api.setMask(layer.id, { type: "path", d });
  }

  function penPreviewPath() {
    if (!penAnchors.length) return "";
    const points = penHover
      ? [
          ...penAnchors,
          { x: penHover.x, y: penHover.y, hx: penHover.x, hy: penHover.y },
        ]
      : penAnchors;
    let d = `M ${points[0].x} ${points[0].y}`;
    for (let index = 1; index < points.length; index += 1) {
      const a = points[index - 1];
      const b = points[index];
      const incoming = inHandle(b);
      d += ` C ${a.hx} ${a.hy} ${incoming.x} ${incoming.y} ${b.x} ${b.y}`;
    }
    return d;
  }

  function onKey(event: KeyboardEvent) {
    if (!studio.maskMode) return;
    if (event.key === "Escape") {
      studio.maskMode = null;
      resetPen();
      draftStart = draftEnd = null;
      drawingMask = false;
    } else if (event.key === "Enter" && studio.maskMode === "pen") {
      finishPen();
    }
  }

  function maskBounds(mask: MaskShape): Box {
    if (mask.type === "rect") {
      return { x: mask.x, y: mask.y, w: mask.width, h: mask.height };
    }
    if (mask.type === "ellipse") {
      return {
        x: mask.cx - mask.rx,
        y: mask.cy - mask.ry,
        w: 2 * mask.rx,
        h: 2 * mask.ry,
      };
    }
    const numbers = (mask.d.match(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi) ?? []).map(Number);
    const xs: number[] = [];
    const ys: number[] = [];
    for (let index = 0; index + 1 < numbers.length; index += 2) {
      xs.push(numbers[index]);
      ys.push(numbers[index + 1]);
    }
    if (!xs.length) return { x: 0, y: 0, w: 0, h: 0 };
    const x = Math.min(...xs);
    const y = Math.min(...ys);
    return {
      x,
      y,
      w: Math.max(...xs) - x,
      h: Math.max(...ys) - y,
    };
  }

  function maskFromBounds(mask: MaskShape, oldBox: Box, newBox: Box): MaskShape {
    if (mask.type === "rect") {
      return {
        type: "rect",
        x: newBox.x,
        y: newBox.y,
        width: newBox.w,
        height: newBox.h,
      };
    }
    if (mask.type === "ellipse") {
      return {
        type: "ellipse",
        cx: newBox.x + newBox.w / 2,
        cy: newBox.y + newBox.h / 2,
        rx: newBox.w / 2,
        ry: newBox.h / 2,
      };
    }
    const scaleX = oldBox.w ? newBox.w / oldBox.w : 1;
    const scaleY = oldBox.h ? newBox.h / oldBox.h : 1;
    let index = 0;
    const d = mask.d.replace(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi, (number) => {
      const value = +number;
      const output =
        index % 2 === 0
          ? newBox.x + (value - oldBox.x) * scaleX
          : newBox.y + (value - oldBox.y) * scaleY;
      index += 1;
      return String(round3(output));
    });
    return { type: "path", d };
  }

  let editKind = $state<EditKind | null>(null);
  let editStart = { x: 0, y: 0 };
  let editBox = { x: 0, y: 0, w: 0, h: 0 };

  function editDown(event: PointerEvent, kind: EditKind) {
    const mask = selectedLayer?.mask;
    if (!mask) return;
    event.preventDefault();
    event.stopPropagation();
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    editKind = kind;
    editStart = toPage(event);
    editBox = maskBounds(mask);
  }

  function editMove(event: PointerEvent) {
    const layer = selectedLayer;
    if (!editKind || !layer?.mask) return;
    const point = toPage(event);
    const scale = layer.scale || 1;
    const dx = (point.x - editStart.x) / scale;
    const dy = (point.y - editStart.y) / scale;
    const oldBox = editBox;
    let newBox: Box;
    if (editKind === "move") {
      newBox = {
        x: oldBox.x + dx,
        y: oldBox.y + dy,
        w: oldBox.w,
        h: oldBox.h,
      };
    } else {
      let left = oldBox.x;
      let top = oldBox.y;
      let right = oldBox.x + oldBox.w;
      let bottom = oldBox.y + oldBox.h;
      if (editKind.includes("w")) left = oldBox.x + dx;
      if (editKind.includes("e")) right = oldBox.x + oldBox.w + dx;
      if (editKind.includes("n")) top = oldBox.y + dy;
      if (editKind.includes("s")) bottom = oldBox.y + oldBox.h + dy;
      if (event.shiftKey && oldBox.w && oldBox.h) {
        const ratio = Math.max(
          Math.abs(right - left) / oldBox.w,
          Math.abs(bottom - top) / oldBox.h,
        );
        if (editKind.includes("w")) {
          left = right - (right > left ? 1 : -1) * oldBox.w * ratio;
        } else {
          right = left + oldBox.w * ratio;
        }
        if (editKind.includes("n")) {
          top = bottom - (bottom > top ? 1 : -1) * oldBox.h * ratio;
        } else {
          bottom = top + oldBox.h * ratio;
        }
      }
      newBox = {
        x: Math.min(left, right),
        y: Math.min(top, bottom),
        w: Math.abs(right - left),
        h: Math.abs(bottom - top),
      };
    }
    layer.mask = maskFromBounds(layer.mask, oldBox, newBox);
  }

  function editUp(event: PointerEvent) {
    if (!editKind) return;
    (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
    editKind = null;
    const layer = selectedLayer;
    if (layer?.mask) void api.setMask(layer.id, layer.mask);
  }

  let scaleKind = $state<Handle | null>(null);
  let scaleBox = { x: 0, y: 0, w: 0, h: 0 };
  let initialScale = 1;

  function scaleDown(event: PointerEvent, kind: Handle) {
    const layer = selectedLayer;
    if (!layer) return;
    event.preventDefault();
    event.stopPropagation();
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    scaleKind = kind;
    const bounds = effectiveBounds(layer);
    scaleBox = { x: bounds.x, y: bounds.y, w: bounds.width, h: bounds.height };
    initialScale = layer.scale || 1;
  }

  function scaleMove(event: PointerEvent) {
    const layer = selectedLayer;
    if (!scaleKind || !layer) return;
    const point = toPage(event);
    const oldBox = scaleBox;
    let left = oldBox.x;
    let top = oldBox.y;
    let right = oldBox.x + oldBox.w;
    let bottom = oldBox.y + oldBox.h;
    if (scaleKind.includes("w")) left = point.x;
    if (scaleKind.includes("e")) right = point.x;
    if (scaleKind.includes("n")) top = point.y;
    if (scaleKind.includes("s")) bottom = point.y;
    const ratio = Math.max(
      Math.abs(right - left) / oldBox.w,
      Math.abs(bottom - top) / oldBox.h,
    );
    if (!Number.isFinite(ratio) || ratio <= 0.001) return;
    const newScale = initialScale * ratio;
    const anchorX = scaleKind.includes("w") ? oldBox.x + oldBox.w : oldBox.x;
    const anchorY = scaleKind.includes("n") ? oldBox.y + oldBox.h : oldBox.y;
    const x = scaleKind.includes("w") ? anchorX - oldBox.w * ratio : anchorX;
    const y = scaleKind.includes("n") ? anchorY - oldBox.h * ratio : anchorY;
    layer.scale = newScale;
    layer.x = Math.round((x - newScale * (layer.crop?.x ?? 0)) * 10) / 10;
    layer.y = Math.round((y - newScale * (layer.crop?.y ?? 0)) * 10) / 10;
  }

  function scaleUp(event: PointerEvent) {
    if (!scaleKind) return;
    (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
    scaleKind = null;
    const layer = selectedLayer;
    if (layer) {
      void api.patchLayer(layer.id, {
        scale: layer.scale,
        x: layer.x,
        y: layer.y,
      });
    }
  }

  function pathToPage(path: string, layer: CompositionLayerT) {
    const scale = layer.scale || 1;
    let index = 0;
    return path.replace(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi, (number) => {
      const value = +number;
      const output =
        index % 2 === 0 ? layer.x + scale * value : layer.y + scale * value;
      index += 1;
      return String(round3(output));
    });
  }
</script>

<svelte:window onkeydown={onKey} />

{#if studio.step === "composition" && selectedLayer?.crop}
  {@const bounds = effectiveBounds(selectedLayer)}
  <svg
    class="overlay"
    viewBox={`0 0 ${page.w} ${page.h}`}
    style:width={`${page.w * pxPerMm}px`}
    style:height={`${page.h * pxPerMm}px`}
  >
    <rect
      class="crop"
      x={bounds.x}
      y={bounds.y}
      width={bounds.width}
      height={bounds.height}
      vector-effect="non-scaling-stroke"
    />
  </svg>
{/if}

{#if studio.step === "composition" && selectedLayer && !studio.maskMode && !studio.maskEdit}
  {@const bounds = effectiveBounds(selectedLayer)}
  {@const handleSize = handleMm}
  <svg
    class="overlay edit"
    viewBox={`0 0 ${page.w} ${page.h}`}
    style:width={`${page.w * pxPerMm}px`}
    style:height={`${page.h * pxPerMm}px`}
    onpointermove={scaleMove}
    onpointerup={scaleUp}
    role="presentation"
  >
    <rect
      class="edit-box"
      x={bounds.x}
      y={bounds.y}
      width={bounds.width}
      height={bounds.height}
      vector-effect="non-scaling-stroke"
    />
    {#each [["nw", bounds.x, bounds.y], ["ne", bounds.x + bounds.width, bounds.y], ["se", bounds.x + bounds.width, bounds.y + bounds.height], ["sw", bounds.x, bounds.y + bounds.height]] as [kind, x, y] (kind)}
      <rect
        class="edit-handle"
        x={(x as number) - handleSize / 2}
        y={(y as number) - handleSize / 2}
        width={handleSize}
        height={handleSize}
        vector-effect="non-scaling-stroke"
        onpointerdown={(event) => scaleDown(event, kind as Handle)}
        role="presentation"
      />
    {/each}
  </svg>
{/if}

{#if studio.step === "composition" && selectedLayer?.mask && studio.maskEdit && !studio.maskMode}
  {@const layer = selectedLayer}
  {@const mask = layer.mask!}
  {@const scale = layer.scale || 1}
  {@const box = maskBounds(mask)}
  {@const x = layer.x + scale * box.x}
  {@const y = layer.y + scale * box.y}
  {@const width = scale * box.w}
  {@const height = scale * box.h}
  {@const handleSize = handleMm}
  <svg
    class="overlay edit"
    viewBox={`0 0 ${page.w} ${page.h}`}
    style:width={`${page.w * pxPerMm}px`}
    style:height={`${page.h * pxPerMm}px`}
    onpointermove={editMove}
    onpointerup={editUp}
    role="presentation"
  >
    {#if mask.type === "rect"}
      <rect
        class="mask"
        x={layer.x + scale * mask.x}
        y={layer.y + scale * mask.y}
        width={scale * mask.width}
        height={scale * mask.height}
        vector-effect="non-scaling-stroke"
      />
    {:else if mask.type === "ellipse"}
      <ellipse
        class="mask"
        cx={layer.x + scale * mask.cx}
        cy={layer.y + scale * mask.cy}
        rx={scale * mask.rx}
        ry={scale * mask.ry}
        vector-effect="non-scaling-stroke"
      />
    {:else}
      <path class="mask" d={pathToPage(mask.d, layer)} vector-effect="non-scaling-stroke" />
    {/if}
    <rect
      class="edit-box"
      x={x}
      y={y}
      width={width}
      height={height}
      vector-effect="non-scaling-stroke"
    />
    <rect
      class="edit-move"
      x={x}
      y={y}
      width={width}
      height={height}
      style:stroke-width={`${handleSize}px`}
      onpointerdown={(event) => editDown(event, "move")}
      role="presentation"
    />
    {#each [["nw", x, y], ["ne", x + width, y], ["se", x + width, y + height], ["sw", x, y + height]] as [kind, handleX, handleY] (kind)}
      <rect
        class="edit-handle"
        x={(handleX as number) - handleSize / 2}
        y={(handleY as number) - handleSize / 2}
        width={handleSize}
        height={handleSize}
        vector-effect="non-scaling-stroke"
        onpointerdown={(event) => editDown(event, kind as Handle)}
        role="presentation"
      />
    {/each}
  </svg>
{/if}

{#if studio.step === "composition" && studio.maskMode && selectedLayer}
  <svg
    class="overlay draw"
    viewBox={`0 0 ${page.w} ${page.h}`}
    style:width={`${page.w * pxPerMm}px`}
    style:height={`${page.h * pxPerMm}px`}
    onpointerdown={maskDown}
    onpointermove={maskMove}
    onpointerup={maskUp}
    ondblclick={finishPen}
    role="presentation"
  >
    {#if draftStart && draftEnd}
      {@const x = Math.min(draftStart.x, draftEnd.x)}
      {@const y = Math.min(draftStart.y, draftEnd.y)}
      {@const width = Math.abs(draftEnd.x - draftStart.x)}
      {@const height = Math.abs(draftEnd.y - draftStart.y)}
      {#if studio.maskMode === "ellipse"}
        <ellipse
          class="draft"
          cx={x + width / 2}
          cy={y + height / 2}
          rx={width / 2}
          ry={height / 2}
          vector-effect="non-scaling-stroke"
        />
      {:else}
        <rect
          class="draft"
          {x}
          {y}
          {width}
          {height}
          vector-effect="non-scaling-stroke"
        />
      {/if}
    {/if}
    {#if studio.maskMode === "pen" && penAnchors.length}
      <path class="draft" d={penPreviewPath()} vector-effect="non-scaling-stroke" />
      {#each penAnchors as anchor}
        <circle
          class="anchor"
          cx={anchor.x}
          cy={anchor.y}
          r="1.4"
          vector-effect="non-scaling-stroke"
        />
      {/each}
    {/if}
  </svg>
{/if}

<style>
  .overlay {
    position: absolute;
    left: 0;
    top: 0;
    z-index: 5;
    pointer-events: none;
    overflow: visible;
  }
  .overlay.draw {
    z-index: 6;
    pointer-events: auto;
    cursor: crosshair;
    touch-action: none;
  }
  .overlay.edit {
    z-index: 6;
  }
  .edit-box {
    fill: none;
    stroke: rgba(46, 133, 255, 0.8);
    stroke-width: 1;
    stroke-dasharray: 3 2;
  }
  .edit-move {
    fill: none;
    stroke: transparent;
    pointer-events: stroke;
    cursor: move;
    touch-action: none;
  }
  .edit-handle {
    fill: #fff;
    stroke: var(--accent);
    stroke-width: 1;
    pointer-events: all;
    cursor: nwse-resize;
    touch-action: none;
  }
  .crop {
    fill: none;
    stroke: rgba(255, 196, 0, 0.9);
    stroke-width: 1;
    stroke-dasharray: 4 3;
  }
  .mask {
    fill: none;
    stroke: rgba(255, 64, 160, 0.95);
    stroke-width: 1;
    stroke-dasharray: 4 3;
  }
  .draft {
    fill: rgba(255, 64, 160, 0.12);
    stroke: rgba(255, 64, 160, 0.95);
    stroke-width: 1.5;
  }
  .anchor {
    fill: #fff;
    stroke: rgba(255, 64, 160, 0.95);
    stroke-width: 1.5;
  }
</style>
