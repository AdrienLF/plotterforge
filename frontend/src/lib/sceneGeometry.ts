import type { CompositionLayerT, CompositionT, MaskShape } from "./types";

export interface SceneRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface LayerSceneGeometry {
  id: string;
  bounds: SceneRect;
  rotated_bounds: SceneRect;
  transform_origin: { x: number; y: number };
  anchor_offset: { x: number; y: number };
  occluders: MaskShape[];
}

const NUMBER_PATTERN = /-?\d*\.?\d+(?:e[-+]?\d+)?/gi;

/**
 * Whether a layer has a raster source that the viewport may request.
 *
 * Generator, imported-SVG, and Cavalry layers are vector-only. Treating a
 * missing pathfinding style as proof of a raster source made those layers fall
 * through to the project's retained import, even after its raster layer had
 * been deleted.
 */
export function layerShowsRaster(
  layer: Pick<
    CompositionLayerT,
    "kind" | "display_mode" | "pathfinding_style"
  >,
) {
  if (layer.kind !== "raster" && layer.kind !== "pathfinding") return false;
  return (
    !layer.pathfinding_style?.enabled ||
    layer.display_mode === "raster" ||
    layer.display_mode === "both"
  );
}

function formatNumber(value: number) {
  return String(Number(value.toFixed(4)));
}

/** Page bounds after crop and scale, before rotation. */
export function effectiveBounds(layer: CompositionLayerT): SceneRect {
  const scale = layer.scale || 1;
  const crop = layer.crop;
  const cropX = crop?.x || 0;
  const cropY = crop?.y || 0;
  const cropWidth = crop?.width || layer.width;
  const cropHeight = crop?.height || layer.height;
  return {
    x: layer.x + scale * cropX,
    y: layer.y + scale * cropY,
    width: scale * cropWidth,
    height: scale * cropHeight,
  };
}

/** Axis-aligned page bounds after rotating around the full content centre. */
export function rotatedPageBounds(layer: CompositionLayerT): SceneRect {
  const bounds = effectiveBounds(layer);
  const rotation = layer.rotation || 0;
  if (!rotation) return bounds;

  const scale = layer.scale || 1;
  const centreX = layer.x + (scale * layer.width) / 2;
  const centreY = layer.y + (scale * layer.height) / 2;
  const radians = (rotation * Math.PI) / 180;
  const cosine = Math.cos(radians);
  const sine = Math.sin(radians);
  const points = [
    [bounds.x, bounds.y],
    [bounds.x + bounds.width, bounds.y],
    [bounds.x, bounds.y + bounds.height],
    [bounds.x + bounds.width, bounds.y + bounds.height],
  ].map(([x, y]) => {
    const dx = x - centreX;
    const dy = y - centreY;
    return {
      x: centreX + dx * cosine - dy * sine,
      y: centreY + dx * sine + dy * cosine,
    };
  });
  const xs = points.map((point) => point.x);
  const ys = points.map((point) => point.y);
  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  return {
    x: minX,
    y: minY,
    width: Math.max(...xs) - minX,
    height: Math.max(...ys) - minY,
  };
}

/** Offset between the visible crop corner and the stored layer anchor. */
export function anchorOffset(layer: CompositionLayerT) {
  const scale = layer.scale || 1;
  return {
    x: scale * (layer.crop?.x || 0),
    y: scale * (layer.crop?.y || 0),
  };
}

/** CSS rotation centre, relative to the cropped viewport element. */
export function transformOrigin(layer: CompositionLayerT) {
  const bounds = effectiveBounds(layer);
  const scale = layer.scale || 1;
  return {
    x: layer.x + (scale * layer.width) / 2 - bounds.x,
    y: layer.y + (scale * layer.height) / 2 - bounds.y,
  };
}

function rectToPage(layer: CompositionLayerT, rect: SceneRect): SceneRect {
  const scale = layer.scale || 1;
  return {
    x: layer.x + scale * rect.x,
    y: layer.y + scale * rect.y,
    width: scale * rect.width,
    height: scale * rect.height,
  };
}

function rectToLayer(layer: CompositionLayerT, rect: SceneRect): SceneRect {
  const scale = layer.scale || 1;
  return {
    x: (rect.x - layer.x) / scale,
    y: (rect.y - layer.y) / scale,
    width: rect.width / scale,
    height: rect.height / scale,
  };
}

/** Convert an upper layer's mask into a lower layer's local coordinates. */
export function maskToLayer(
  layer: CompositionLayerT,
  upper: CompositionLayerT,
  mask: MaskShape,
): MaskShape | null {
  if (mask.type === "rect") {
    return { type: "rect", ...rectToLayer(layer, rectToPage(upper, mask)) };
  }
  if (mask.type === "path") {
    const upperScale = upper.scale || 1;
    const layerScale = layer.scale || 1;
    let index = 0;
    const d = mask.d.replace(NUMBER_PATTERN, (number) => {
      const value = Number(number);
      const pageValue =
        index % 2 === 0
          ? upper.x + upperScale * value
          : upper.y + upperScale * value;
      const origin = index % 2 === 0 ? layer.x : layer.y;
      index += 1;
      return formatNumber((pageValue - origin) / layerScale);
    });
    return { type: "path", d };
  }
  return null;
}

export function occludersForLayer(
  layers: CompositionLayerT[],
  layerId: string,
): MaskShape[] {
  const visible = layers.filter((layer) => layer.visible);
  const index = visible.findIndex((layer) => layer.id === layerId);
  if (index < 0) return [];

  const occluders: MaskShape[] = [];
  const layer = visible[index];
  for (const upper of visible.slice(index + 1)) {
    if (!upper.occlude_below || !upper.occlusion_mask) continue;
    const mapped = maskToLayer(layer, upper, upper.occlusion_mask);
    if (mapped) occluders.push(mapped);
  }
  return occluders;
}

/** The complete pure geometry model rendered by LayerScene.svelte. */
export function compositionSceneGeometry(
  composition: CompositionT,
): { layers: LayerSceneGeometry[] } {
  return {
    layers: composition.layers
      .filter((layer) => layer.visible)
      .map((layer) => ({
        id: layer.id,
        bounds: effectiveBounds(layer),
        rotated_bounds: rotatedPageBounds(layer),
        transform_origin: transformOrigin(layer),
        anchor_offset: anchorOffset(layer),
        occluders: occludersForLayer(composition.layers, layer.id),
      })),
  };
}

/** Convert a layer-local mask to the CSS clip used by the live viewport. */
export function maskClip(layer: CompositionLayerT, pxPerMm: number): string {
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
  return `path("${mask.d.replace(NUMBER_PATTERN, (number) =>
    String(Number(number) * scale),
  )}")`;
}
