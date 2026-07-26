<script lang="ts">
  import { api } from "../../lib/api";
  import { studio } from "../../lib/state.svelte";
  import { pageToSource, type SourceRect } from "../../lib/viewportTransform";
  import FieldPaintBar from "../FieldPaintBar.svelte";

  let {
    sourceRect,
    pxPerMm,
    toPage,
  }: {
    sourceRect: SourceRect;
    pxPerMm: number;
    toPage: (event: PointerEvent) => { x: number; y: number };
  } = $props();

  let paintCanvas = $state<HTMLCanvasElement | null>(null);
  let paintInited = false;
  let paintingStroke = false;
  let lastPaint: { x: number; y: number } | null = null;

  $effect(() => {
    if (studio.fieldPaint && paintCanvas) {
      if (!paintInited) {
        const context = paintCanvas.getContext("2d")!;
        context.fillStyle = "#808080";
        context.fillRect(0, 0, paintCanvas.width, paintCanvas.height);
        paintInited = true;
      }
    } else {
      paintInited = false;
    }
  });

  function paintPosition(event: PointerEvent) {
    const rect = paintCanvas!.getBoundingClientRect();
    return {
      x: (event.clientX - rect.left) * (paintCanvas!.width / rect.width),
      y: (event.clientY - rect.top) * (paintCanvas!.height / rect.height),
    };
  }

  function paintStamp(x: number, y: number) {
    const paint = studio.fieldPaint;
    if (!paint || !paintCanvas) return;
    const context = paintCanvas.getContext("2d")!;
    const radius = Math.max(2, paint.brush);
    const value = Math.round(paint.value * 255);
    const gradient = context.createRadialGradient(x, y, 0, x, y, radius);
    gradient.addColorStop(0, `rgba(${value},${value},${value},0.85)`);
    gradient.addColorStop(1, `rgba(${value},${value},${value},0)`);
    context.fillStyle = gradient;
    context.beginPath();
    context.arc(x, y, radius, 0, Math.PI * 2);
    context.fill();
  }

  function paintDown(event: PointerEvent) {
    if (!studio.fieldPaint) return;
    event.preventDefault();
    event.stopPropagation();
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    paintingStroke = true;
    const point = paintPosition(event);
    paintStamp(point.x, point.y);
    lastPaint = point;
  }

  function paintMove(event: PointerEvent) {
    if (!paintingStroke || !lastPaint) return;
    const point = paintPosition(event);
    const distance = Math.hypot(point.x - lastPaint.x, point.y - lastPaint.y);
    const step = Math.max(2, (studio.fieldPaint?.brush ?? 20) / 4);
    for (let offset = step; offset < distance; offset += step) {
      paintStamp(
        lastPaint.x + ((point.x - lastPaint.x) * offset) / distance,
        lastPaint.y + ((point.y - lastPaint.y) * offset) / distance,
      );
    }
    paintStamp(point.x, point.y);
    lastPaint = point;
  }

  function paintUp(event: PointerEvent) {
    paintingStroke = false;
    lastPaint = null;
    (event.currentTarget as HTMLElement).releasePointerCapture?.(event.pointerId);
  }

  function clearPaint() {
    if (!paintCanvas) return;
    const context = paintCanvas.getContext("2d")!;
    context.fillStyle = "#808080";
    context.fillRect(0, 0, paintCanvas.width, paintCanvas.height);
  }

  async function savePaint() {
    if (!paintCanvas || !studio.fieldPaint) return;
    const name = studio.fieldPaint.name.trim() || "Field mask";
    await api.createFieldMask(name, paintCanvas.toDataURL("image/png"));
    studio.fieldPaint = null;
  }

  function selectRegion(event: PointerEvent) {
    if (!studio.regionSelecting) return;
    event.preventDefault();
    event.stopPropagation();
    const point = pageToSource(toPage(event), sourceRect);
    if (!point) return;
    if (event.button === 2 || event.altKey) {
      studio.regionNegativePoints = [...studio.regionNegativePoints, point];
    } else {
      studio.regionPositivePoints = [...studio.regionPositivePoints, point];
    }
    void api.predictRegion();
  }
</script>

<div
  class="source-frame"
  style:left={`${sourceRect.x * pxPerMm}px`}
  style:top={`${sourceRect.y * pxPerMm}px`}
  style:width={`${sourceRect.w * pxPerMm}px`}
  style:height={`${sourceRect.h * pxPerMm}px`}
>
  <img class="src" src={studio.imageUrl!} alt="source" />
  {#if studio.regionDraftMask}
    <img class="region-mask-preview" src={studio.regionDraftMask} alt="" />
  {/if}
  {#if studio.fieldPaint}
    <canvas
      class="field-paint-canvas"
      bind:this={paintCanvas}
      width={studio.imageW || 800}
      height={studio.imageH || 800}
      onpointerdown={paintDown}
      onpointermove={paintMove}
      onpointerup={paintUp}
      onpointercancel={paintUp}
    ></canvas>
  {/if}
  {#each studio.regionPositivePoints as point}
    <span
      class="region-point positive"
      style:left={`${point.x * sourceRect.scale * pxPerMm}px`}
      style:top={`${point.y * sourceRect.scale * pxPerMm}px`}
    ></span>
  {/each}
  {#each studio.regionNegativePoints as point}
    <span
      class="region-point negative"
      style:left={`${point.x * sourceRect.scale * pxPerMm}px`}
      style:top={`${point.y * sourceRect.scale * pxPerMm}px`}
    ></span>
  {/each}
</div>

{#if studio.regionSelecting}
  <div
    class="region-select-overlay"
    onpointerdown={selectRegion}
    oncontextmenu={(event) => event.preventDefault()}
    role="presentation"
  ></div>
{/if}

<FieldPaintBar onClear={clearPaint} onSave={savePaint} onCancel={() => (studio.fieldPaint = null)} />

<style>
  .source-frame {
    position: absolute;
    overflow: hidden;
    background: #fff;
  }
  .src {
    width: 100%;
    height: 100%;
    object-fit: fill;
    opacity: 0.85;
    display: block;
    pointer-events: none;
  }
  .region-mask-preview {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: fill;
    opacity: 0.38;
    mix-blend-mode: multiply;
    filter: sepia(1) saturate(6) hue-rotate(145deg);
    pointer-events: none;
  }
  .field-paint-canvas {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    opacity: 0.55;
    cursor: crosshair;
    touch-action: none;
  }
  .region-select-overlay {
    position: absolute;
    inset: 0;
    z-index: 7;
    cursor: crosshair;
    touch-action: none;
  }
  .region-point {
    position: absolute;
    width: 10px;
    height: 10px;
    margin: -5px 0 0 -5px;
    border: 2px solid #fff;
    border-radius: 50%;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.75);
    pointer-events: none;
  }
  .region-point.positive {
    background: #21c46b;
  }
  .region-point.negative {
    background: #f04c5e;
  }
</style>
