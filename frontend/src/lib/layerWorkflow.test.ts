import { describeLayerWorkflow } from "./layerWorkflow.js";
import type { CompositionLayerT, PathfindingStyleT } from "./types.js";

const catalog = {
  pfms: [{ id: "shape_dither", name: "Shape Dither" }],
  generators: [{ id: "spokes_and_circles", name: "Spokes & Circles" }],
};

function layer(overrides: Partial<CompositionLayerT>): CompositionLayerT {
  return { id: "l1", name: "Layer", kind: "raster", source: {}, ...overrides } as CompositionLayerT;
}

function style(pfm_id: string, status: PathfindingStyleT["status"]): PathfindingStyleT {
  return { enabled: true, pfm_id, params: {}, status };
}

const cases: { name: string; layer: CompositionLayerT; expected: { name: string; status: string } }[] = [
  {
    // The regression: path finding on an imported photo keeps kind 'raster',
    // so keying off kind denied strokes that are on the page.
    name: "raster layer that has run path finding",
    layer: layer({
      kind: "raster",
      source: { pfm_id: "shape_dither" },
      pathfinding_style: style("shape_dither", "clean"),
    }),
    expected: { name: "Shape Dither", status: "clean" },
  },
  {
    name: "vector-only path-finding layer keeps its stale badge",
    layer: layer({
      kind: "pathfinding",
      source: { pfm_id: "shape_dither" },
      pathfinding_style: style("shape_dither", "stale"),
    }),
    expected: { name: "Shape Dither", status: "stale" },
  },
  {
    name: "imported photo with no run yet",
    layer: layer({ kind: "raster" }),
    expected: { name: "no path finding", status: "" },
  },
  {
    // Configured but never generated: no strokes exist, so claiming the module
    // would be a lie in the other direction.
    name: "style chosen but never generated",
    layer: layer({ kind: "raster", pathfinding_style: style("shape_dither", "stale") }),
    expected: { name: "no path finding", status: "" },
  },
  {
    name: "unknown module falls back to its id",
    layer: layer({
      kind: "pathfinding",
      source: { pfm_id: "retired_pfm" },
      pathfinding_style: style("retired_pfm", "clean"),
    }),
    expected: { name: "retired_pfm", status: "clean" },
  },
  {
    name: "empty generator layer",
    layer: layer({
      kind: "generate",
      source: { generator_id: "spokes_and_circles", generated: false },
    }),
    expected: { name: "✦ Spokes & Circles", status: "empty" },
  },
  {
    name: "generator layer holding artwork",
    layer: layer({ kind: "generate", source: { generator_id: "spokes_and_circles" } }),
    expected: { name: "✦ Spokes & Circles", status: "" },
  },
  {
    name: "cavalry capture",
    layer: layer({ kind: "svg", source: { bridge: "cavalry" } }),
    expected: { name: "Cavalry", status: "" },
  },
  {
    name: "imported svg",
    layer: layer({ kind: "svg" }),
    expected: { name: "Vector artwork", status: "" },
  },
];

for (const testCase of cases) {
  const actual = describeLayerWorkflow(testCase.layer, catalog);
  if (actual.name !== testCase.expected.name || actual.status !== testCase.expected.status) {
    throw new Error(
      `${testCase.name}: expected ${JSON.stringify(testCase.expected)}, got ${JSON.stringify(actual)}`,
    );
  }
}

console.log("layer workflow labels ok");
