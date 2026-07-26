import {
  clientToPage,
  fitViewport,
  pageToSource,
  zoomAt,
} from "./viewportTransform.js";

function close(actual: number, expected: number, label: string) {
  if (Math.abs(actual - expected) > 0.001) {
    throw new Error(`${label}: expected ${expected}, got ${actual}`);
  }
}

const fitted = fitViewport({ w: 1000, h: 800 }, { w: 200, h: 100 }, 2);
close(fitted.zoom, 2.25, "fit uses limiting viewport dimension");
close(fitted.tx, 50, "fit centres page horizontally");
close(fitted.ty, 175, "fit centres page vertically");

const zoomed = zoomAt({ zoom: 2, tx: 10, ty: 20 }, { x: 100, y: 80 }, -1);
close(zoomed.zoom, 2.2, "wheel up zooms in");
close((100 - zoomed.tx) / zoomed.zoom, (100 - 10) / 2, "zoom keeps cursor x fixed");
close((80 - zoomed.ty) / zoomed.zoom, (80 - 20) / 2, "zoom keeps cursor y fixed");

const pagePoint = clientToPage(
  { x: 60, y: 120 },
  { left: 10, top: 20, width: 100, height: 200 },
  { w: 300, h: 400 },
);
close(pagePoint.x, 150, "client x converts to page mm");
close(pagePoint.y, 200, "client y converts to page mm");

const sourcePoint = pageToSource(
  { x: 30, y: 50 },
  { x: 10, y: 20, w: 80, h: 60, scale: 0.5 },
);
if (sourcePoint?.x !== 40 || sourcePoint.y !== 60) {
  throw new Error(`source mapping: expected 40,60 got ${JSON.stringify(sourcePoint)}`);
}
if (pageToSource({ x: 5, y: 50 }, { x: 10, y: 20, w: 80, h: 60, scale: 0.5 })) {
  throw new Error("source mapping should reject page margin");
}

console.log("viewport transforms ok");
