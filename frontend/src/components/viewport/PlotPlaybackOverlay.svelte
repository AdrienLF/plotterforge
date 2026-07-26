<script lang="ts">
  import { plotPlayback, type Seg } from "../../lib/plotPlayback.svelte";
  import type { ViewportPage } from "../../lib/viewportTransform";

  let {
    page,
    pxPerMm,
  }: {
    page: ViewportPage;
    pxPerMm: number;
  } = $props();

  let inkCanvas: HTMLCanvasElement | undefined = $state();
  let liveCanvas: HTMLCanvasElement | undefined = $state();
  let inkDrawnUpTo = -1;
  let inkLoadGeneration = -1;

  function applyStyle(ctx: CanvasRenderingContext2D, segment: Seg) {
    if (segment.kind === 2) {
      ctx.strokeStyle = segment.colour;
      ctx.lineWidth = 0.3;
      ctx.setLineDash([]);
    } else {
      ctx.strokeStyle = "rgba(128,128,128,0.35)";
      ctx.lineWidth = 0.15;
      ctx.setLineDash([1.5, 1.5]);
    }
  }

  // Server Y is negative-down; negate to draw back in top-left millimetres.
  function strokeSegment(
    ctx: CanvasRenderingContext2D,
    segment: Seg,
    endX: number,
    endY: number,
  ) {
    if (segment.kind === 0) return;
    applyStyle(ctx, segment);
    ctx.beginPath();
    ctx.moveTo(segment.x0, -segment.y0);
    ctx.lineTo(endX, -endY);
    ctx.stroke();
  }

  function drawFrame(time: number, generation: number) {
    if (!inkCanvas || !liveCanvas || !plotPlayback.loaded) return;
    const ink = inkCanvas.getContext("2d");
    const live = liveCanvas.getContext("2d");
    if (!ink || !live) return;

    const completed = plotPlayback.segIndexAtOrBefore(time);
    if (generation !== inkLoadGeneration || completed < inkDrawnUpTo) {
      ink.setTransform(1, 0, 0, 1, 0, 0);
      ink.clearRect(0, 0, inkCanvas.width, inkCanvas.height);
      ink.setTransform(pxPerMm, 0, 0, pxPerMm, 0, 0);
      inkDrawnUpTo = -1;
      inkLoadGeneration = generation;
    }
    if (completed > inkDrawnUpTo) {
      ink.setTransform(pxPerMm, 0, 0, pxPerMm, 0, 0);
      for (let index = inkDrawnUpTo + 1; index <= completed; index += 1) {
        const segment = plotPlayback.segAt(index);
        strokeSegment(ink, segment, segment.x1, segment.y1);
      }
      inkDrawnUpTo = completed;
    }

    live.setTransform(1, 0, 0, 1, 0, 0);
    live.clearRect(0, 0, liveCanvas.width, liveCanvas.height);
    live.setTransform(pxPerMm, 0, 0, pxPerMm, 0, 0);
    const current = completed + 1;
    let dotX = 0;
    let dotY = 0;
    let dotColour = "#000000";
    if (current < plotPlayback.segCount) {
      const segment = plotPlayback.segAt(current);
      const duration = segment.t1 - segment.t0;
      const fraction =
        duration <= 0 ? 1 : Math.min(1, Math.max(0, (time - segment.t0) / duration));
      const endX = segment.x0 + (segment.x1 - segment.x0) * fraction;
      const endY = segment.y0 + (segment.y1 - segment.y0) * fraction;
      strokeSegment(live, segment, endX, endY);
      dotX = endX;
      dotY = endY;
      dotColour = segment.colour;
    } else if (completed >= 0) {
      const segment = plotPlayback.segAt(completed);
      dotX = segment.x1;
      dotY = segment.y1;
      dotColour = segment.colour;
    }
    live.setLineDash([]);
    live.fillStyle = dotColour;
    live.beginPath();
    live.arc(dotX, -dotY, 0.6, 0, Math.PI * 2);
    live.fill();
  }

  $effect(() => {
    const time = plotPlayback.currentTime;
    const generation = plotPlayback.loadGeneration;
    void page.w;
    void page.h;
    drawFrame(time, generation);
  });
</script>

<canvas
  class="plot-ink"
  bind:this={inkCanvas}
  width={page.w * pxPerMm}
  height={page.h * pxPerMm}
></canvas>
<canvas
  class="plot-live"
  bind:this={liveCanvas}
  width={page.w * pxPerMm}
  height={page.h * pxPerMm}
></canvas>

<style>
  canvas {
    position: absolute;
    top: 0;
    left: 0;
    pointer-events: none;
  }
  .plot-live {
    z-index: 1;
  }
</style>
