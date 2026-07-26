<script lang="ts">
  import { layerShowsRaster } from "../../lib/sceneGeometry";
  import type { CompositionLayerT } from "../../lib/types";

  let { layer }: { layer: CompositionLayerT } = $props();

  const showsRaster = $derived(layerShowsRaster(layer) && !!layer.image_path);
  const showsPaths = $derived(
    (layer.pathfinding_style?.enabled ?? true) &&
      layer.display_mode !== "raster" &&
      !!layer.svg,
  );
  const rasterUrl = $derived(
    `/api/composition/layers/${layer.id}/thumbnail?v=${encodeURIComponent(layer.image_path)}`,
  );
  const pathsUrl = $derived(
    `data:image/svg+xml;charset=utf-8,${encodeURIComponent(layer.svg)}`,
  );
</script>

<div
  class="layer-thumbnail"
  class:empty={!showsRaster && !showsPaths}
  data-kind={layer.kind}
  aria-hidden="true"
>
  {#if showsRaster}
    <img class="raster-thumbnail" src={rasterUrl} alt="" loading="lazy" />
  {/if}
  {#if showsPaths}
    <img class="vector-thumbnail" src={pathsUrl} alt="" />
  {/if}
</div>

<style>
  .layer-thumbnail {
    position: relative;
    width: 46px;
    height: 46px;
    overflow: hidden;
    border: 1px solid var(--line);
    border-radius: 3px;
    background:
      linear-gradient(45deg, #252a31 25%, transparent 25%),
      linear-gradient(-45deg, #252a31 25%, transparent 25%),
      linear-gradient(45deg, transparent 75%, #252a31 75%),
      linear-gradient(-45deg, transparent 75%, #252a31 75%),
      #f7f7f7;
    background-position:
      0 0,
      0 4px,
      4px -4px,
      -4px 0;
    background-size: 8px 8px;
  }
  .layer-thumbnail.empty {
    background:
      linear-gradient(135deg, transparent 48%, var(--line) 49%, var(--line) 51%, transparent 52%),
      var(--panel);
  }
  img {
    position: absolute;
    inset: 0;
    display: block;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
</style>
