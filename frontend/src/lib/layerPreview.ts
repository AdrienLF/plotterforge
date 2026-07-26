const NON_RENDERING_BLOCKS =
  /<(?:[A-Za-z_][\w.-]*:)?(?:defs|metadata|title|desc|style|script)\b[^>]*>[\s\S]*?<\/(?:[A-Za-z_][\w.-]*:)?(?:defs|metadata|title|desc|style|script)\s*>/gi;
const DRAWABLE_ELEMENT =
  /<(?:[A-Za-z_][\w.-]*:)?(?:path|line|polyline|polygon|rect|circle|ellipse|text|image|use|foreignObject)\b/i;

/**
 * Empty layers still carry an SVG document shell. A preview only counts that
 * shell as artwork when it contains an element that can render outside defs.
 */
export function svgHasVisibleArtwork(svg: string) {
  return DRAWABLE_ELEMENT.test(svg.replace(NON_RENDERING_BLOCKS, ""));
}
