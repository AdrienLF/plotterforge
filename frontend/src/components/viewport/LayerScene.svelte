<script lang="ts">
  import { renderFlatNibPreview, penMatchSvg } from "../../lib/flatNib";
  import {
    effectiveBounds,
    maskClip,
    occludersForLayer,
    transformOrigin,
  } from "../../lib/sceneGeometry";
  import { studio } from "../../lib/state.svelte";
  import type { CompositionLayerT } from "../../lib/types";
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

</script>

{#each studio.composition.layers.filter((layer) => layer.visible) as layer (layer.id)}
  {@const bounds = effectiveBounds(layer)}
  {@const cropX = layer.crop?.x ?? 0}
  {@const cropY = layer.crop?.y ?? 0}
  {@const origin = transformOrigin(layer)}
  {@const occluders = occludersForLayer(studio.composition.layers, layer.id)}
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
      ? `${origin.x * pxPerMm}px ${origin.y * pxPerMm}px`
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
      style:clip-path={maskClip(layer, pxPerMm)}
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
