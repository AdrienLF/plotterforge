<script lang="ts">
  import { renderFlatNibPreview, penMatchSvg } from "../../lib/flatNib";
  import { effectiveBounds, studio } from "../../lib/state.svelte";
  import type { CompositionLayerT, MaskShape } from "../../lib/types";
  import type { ViewportPage } from "../../lib/viewportTransform";

  let {
    page,
    pxPerMm,
    previewActive,
    onLayerPointerDown,
  }: {
    page: ViewportPage & { canvas: string };
    pxPerMm: number;
    previewActive: boolean;
    onLayerPointerDown: (event: PointerEvent, layerId: string) => void;
  } = $props();

  function displayMode(layer: CompositionLayerT) {
    return layer.display_mode ?? "pathfinding";
  }

  function layerShowsRaster(layer: CompositionLayerT) {
    return (
      !layer.pathfinding_style?.enabled ||
      displayMode(layer) === "raster" ||
      displayMode(layer) === "both"
    );
  }

  function layerShowsPaths(layer: CompositionLayerT) {
    return (layer.pathfinding_style?.enabled ?? true) && displayMode(layer) !== "raster";
  }

  function layerRasterUrl(layer: CompositionLayerT) {
    const stamp =
      layer.pathfinding_style?.cache?.generated_at ?? layer.region_id ?? layer.id;
    return `/api/composition/layers/${layer.id}/raster?v=${encodeURIComponent(String(stamp))}`;
  }

  // Dense path layers are rasterized once and cached as data URLs. Panning and
  // zooming then composite a bitmap instead of repainting thousands of paths.
  const pathsUrlCache = new Map<string, { key: string; url: string }>();

  function layerPathsUrl(layer: CompositionLayerT) {
    const pens = studio.drawingSet?.pens ?? [];
    const penSignature = pens
      .map(
        (pen) =>
          `${pen.enabled ? 1 : 0}:${pen.name}:${pen.colour}:${pen.stroke_mm}:${pen.nib_shape}:${pen.start_angle_deg}`,
      )
      .join("|");
    const key = `${studio.showPenPreview ? 1 : 0}|${layer.kind}|${penSignature}|${layer.svg}`;
    const cached = pathsUrlCache.get(layer.id);
    if (cached?.key === key) return cached.url;

    let svg = layer.svg;
    if (!studio.showPenPreview) {
      svg = svg.replace(/stroke-width="[^"]*"/g, 'stroke-width="0.2"');
    } else {
      if (layer.kind === "svg") svg = penMatchSvg(svg, pens);
      if (pens.some((pen) => pen.enabled && pen.nib_shape === "flat")) {
        svg = renderFlatNibPreview(svg, pens);
      }
    }
    const url = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
    pathsUrlCache.set(layer.id, { key, url });
    return url;
  }

  function maskClip(layer: CompositionLayerT): string {
    const mask = layer.mask;
    if (!mask) return "none";
    const scale = (layer.scale || 1) * pxPerMm;
    if (mask.type === "rect") {
      const left = mask.x * scale;
      const top = mask.y * scale;
      const right = (mask.x + mask.width) * scale;
      const bottom = (mask.y + mask.height) * scale;
      return `polygon(${left}px ${top}px, ${right}px ${top}px, ${right}px ${bottom}px, ${left}px ${bottom}px)`;
    }
    if (mask.type === "ellipse") {
      return `ellipse(${mask.rx * scale}px ${mask.ry * scale}px at ${mask.cx * scale}px ${mask.cy * scale}px)`;
    }
    return `path("${mask.d.replace(
      /-?\d*\.?\d+(?:e[-+]?\d+)?/gi,
      (number) => String(+number * scale),
    )}")`;
  }

  type Rect = { x: number; y: number; width: number; height: number };
  const round3 = (value: number) => Math.round(value * 1000) / 1000;

  function rectToPage(layer: CompositionLayerT, rect: Rect): Rect {
    const scale = layer.scale || 1;
    return {
      x: layer.x + scale * rect.x,
      y: layer.y + scale * rect.y,
      width: scale * rect.width,
      height: scale * rect.height,
    };
  }

  function rectToLayer(layer: CompositionLayerT, rect: Rect): Rect {
    const scale = layer.scale || 1;
    return {
      x: (rect.x - layer.x) / scale,
      y: (rect.y - layer.y) / scale,
      width: rect.width / scale,
      height: rect.height / scale,
    };
  }

  // Convert an upper layer's occlusion mask into the lower layer's local space.
  // Phase 10 replaces this frontend mirror with an authoritative scene contract.
  function maskToLayer(
    layer: CompositionLayerT,
    upper: CompositionLayerT,
    mask: MaskShape,
  ): MaskShape | null {
    if (mask.type === "rect") {
      const rect = rectToLayer(layer, rectToPage(upper, mask));
      return { type: "rect", ...rect };
    }
    if (mask.type === "path") {
      const upperScale = upper.scale || 1;
      const layerScale = layer.scale || 1;
      let index = 0;
      const d = mask.d.replace(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi, (number) => {
        const value = +number;
        const pageValue =
          index % 2 === 0
            ? upper.x + upperScale * value
            : upper.y + upperScale * value;
        const origin = index % 2 === 0 ? layer.x : layer.y;
        index += 1;
        return String(round3((pageValue - origin) / layerScale));
      });
      return { type: "path", d };
    }
    return null;
  }

  function occludersForLayer(layer: CompositionLayerT): MaskShape[] {
    const visible = studio.composition.layers.filter((candidate) => candidate.visible);
    const index = visible.indexOf(layer);
    if (index < 0) return [];
    const occluders: MaskShape[] = [];
    for (const upper of visible.slice(index + 1)) {
      const mask = upper.occlusion_mask;
      if (!upper.occlude_below || !mask) continue;
      const mapped = maskToLayer(layer, upper, mask);
      if (mapped) occluders.push(mapped);
    }
    return occluders;
  }
</script>

{#each studio.composition.layers.filter((layer) => layer.visible) as layer (layer.id)}
  {@const bounds = effectiveBounds(layer)}
  {@const cropX = layer.crop?.x ?? 0}
  {@const cropY = layer.crop?.y ?? 0}
  {@const occluders = occludersForLayer(layer)}
  <div
    class="art"
    class:selected={layer.id === studio.composition.selected_layer_id}
    class:show-bounds={studio.showLayerBounds}
    class:preview-off={previewActive}
    style:left={`${bounds.x * pxPerMm}px`}
    style:top={`${bounds.y * pxPerMm}px`}
    style:width={`${bounds.width * pxPerMm}px`}
    style:height={`${bounds.height * pxPerMm}px`}
    style:transform={layer.rotation ? `rotate(${layer.rotation}deg)` : undefined}
    style:transform-origin={layer.rotation
      ? `${(layer.x + (layer.scale || 1) * (layer.width / 2) - bounds.x) * pxPerMm}px ${(layer.y + (layer.scale || 1) * (layer.height / 2) - bounds.y) * pxPerMm}px`
      : undefined}
    onpointerdown={(event) => onLayerPointerDown(event, layer.id)}
    role="application"
    aria-label={`Layer ${layer.name}`}
  >
    <div
      class="svgwrap"
      style:left={`${-cropX * (layer.scale || 1) * pxPerMm}px`}
      style:top={`${-cropY * (layer.scale || 1) * pxPerMm}px`}
      style:width={`${layer.width * (layer.scale || 1) * pxPerMm}px`}
      style:height={`${layer.height * (layer.scale || 1) * pxPerMm}px`}
      style:clip-path={maskClip(layer)}
    >
      {#if layerShowsRaster(layer)}
        <img class="layer-raster" src={layerRasterUrl(layer)} alt="" />
      {/if}
      {#if layerShowsPaths(layer)}
        <img class="layer-paths" src={layerPathsUrl(layer)} alt="" />
      {/if}
      {#if occluders.length}
        <svg
          class="knockout"
          viewBox={`0 0 ${layer.width} ${layer.height}`}
          style:width={`${layer.width * (layer.scale || 1) * pxPerMm}px`}
          style:height={`${layer.height * (layer.scale || 1) * pxPerMm}px`}
        >
          {#each occluders as mask, index (index)}
            {#if mask.type === "rect"}
              <rect
                x={mask.x}
                y={mask.y}
                width={mask.width}
                height={mask.height}
                fill={page.canvas}
              />
            {:else if mask.type === "path"}
              <path d={mask.d} fill={page.canvas} />
            {/if}
          {/each}
        </svg>
      {/if}
    </div>
  </div>
{/each}

<style>
  .art {
    cursor: grab;
    outline: 1px solid rgba(17, 17, 17, 0.3);
    overflow: hidden;
    position: absolute;
    touch-action: none;
    z-index: 4;
  }
  .art.selected {
    outline: 1px solid var(--accent);
    outline-offset: 2px;
  }
  .art.show-bounds {
    box-shadow: inset 0 0 0 1px rgba(46, 139, 255, 0.55);
  }
  .art.show-bounds:not(.selected) {
    outline: 1px dashed rgba(46, 139, 255, 0.55);
    outline-offset: 1px;
  }
  .art:active {
    cursor: grabbing;
  }
  .art.preview-off {
    display: none;
  }
  .svgwrap,
  .knockout {
    position: absolute;
    pointer-events: none;
  }
  .layer-raster,
  .layer-paths {
    display: block;
    height: 100%;
    left: 0;
    object-fit: fill;
    pointer-events: none;
    position: absolute;
    top: 0;
    width: 100%;
  }
</style>
