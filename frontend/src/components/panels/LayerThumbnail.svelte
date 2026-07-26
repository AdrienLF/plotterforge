<script lang="ts">
  import { svgHasVisibleArtwork } from "../../lib/layerPreview";
  import { layerShowsRaster } from "../../lib/sceneGeometry";
  import type { CompositionLayerT, CompositionT } from "../../lib/types";

  let {
    layer,
    page,
  }: {
    layer: CompositionLayerT;
    page: CompositionT["page"];
  } = $props();

  const showsRaster = $derived(layerShowsRaster(layer) && !!layer.image_path);
  const showsPaths = $derived(
    (layer.pathfinding_style?.enabled ?? true) &&
      layer.display_mode !== "raster" &&
      svgHasVisibleArtwork(layer.svg),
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
  style={`aspect-ratio: ${page.width} / ${page.height}`}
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
    overflow: hidden;
    border: 1px solid var(--line);
    border-radius: 3px;
    background-color: #fff;
  }
  .layer-thumbnail.empty {
    background-color: #f5f6f7;
    background-image: conic-gradient(
      rgb(17 24 39 / 6%) 25%,
      transparent 0 50%,
      rgb(17 24 39 / 6%) 0 75%,
      transparent 0
    );
    background-size: 10px 10px;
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
