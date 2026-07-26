export interface ViewportPage {
  w: number;
  h: number;
}

export interface ViewportTransform {
  zoom: number;
  tx: number;
  ty: number;
}

export interface ClientRectLike {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface SourceRect {
  x: number;
  y: number;
  w: number;
  h: number;
  scale: number;
}

/** Fit a page into the measured viewport with a small working margin. */
export function fitViewport(
  viewport: { w: number; h: number },
  page: ViewportPage,
  pxPerMm: number,
): ViewportTransform {
  if (!viewport.w || !viewport.h || !page.w || !page.h) {
    return { zoom: 1, tx: 0, ty: 0 };
  }
  const zoom = Math.min(
    viewport.w / (page.w * pxPerMm),
    viewport.h / (page.h * pxPerMm),
  ) * 0.9;
  return {
    zoom,
    tx: (viewport.w - page.w * pxPerMm * zoom) / 2,
    ty: (viewport.h - page.h * pxPerMm * zoom) / 2,
  };
}

/** Zoom around the cursor so the page point beneath it does not jump. */
export function zoomAt(
  current: ViewportTransform,
  cursor: { x: number; y: number },
  direction: number,
): ViewportTransform {
  const factor = direction < 0 ? 1.1 : 1 / 1.1;
  const zoom = Math.min(40, Math.max(0.05, current.zoom * factor));
  return {
    zoom,
    tx: cursor.x - (cursor.x - current.tx) * (zoom / current.zoom),
    ty: cursor.y - (cursor.y - current.ty) * (zoom / current.zoom),
  };
}

/** Convert a browser pointer into page millimetres. */
export function clientToPage(
  client: { x: number; y: number },
  rect: ClientRectLike,
  page: ViewportPage,
) {
  return {
    x: (client.x - rect.left) * (page.w / rect.width),
    y: (client.y - rect.top) * (page.h / rect.height),
  };
}

/** Convert page millimetres into source-image pixels, rejecting the margin. */
export function pageToSource(
  point: { x: number; y: number },
  source: SourceRect,
) {
  if (
    point.x < source.x ||
    point.y < source.y ||
    point.x > source.x + source.w ||
    point.y > source.y + source.h
  ) {
    return null;
  }
  return {
    x: Math.round((point.x - source.x) / source.scale),
    y: Math.round((point.y - source.y) / source.scale),
  };
}
