import fixtures from "./fixtures/scene-geometry.json";
import {
  compositionSceneGeometry,
  layerShowsRaster,
} from "./sceneGeometry.js";
import type { CompositionT } from "./types.js";

function compare(actual: unknown, expected: unknown, path: string) {
  if (typeof actual === "number" && typeof expected === "number") {
    if (Math.abs(actual - expected) > 0.000001) {
      throw new Error(`${path}: expected ${expected}, got ${actual}`);
    }
    return;
  }
  if (Array.isArray(actual) && Array.isArray(expected)) {
    if (actual.length !== expected.length) {
      throw new Error(`${path}: expected ${expected.length} items, got ${actual.length}`);
    }
    actual.forEach((value, index) =>
      compare(value, expected[index], `${path}[${index}]`),
    );
    return;
  }
  if (
    actual !== null &&
    expected !== null &&
    typeof actual === "object" &&
    typeof expected === "object"
  ) {
    const actualRecord = actual as Record<string, unknown>;
    const expectedRecord = expected as Record<string, unknown>;
    const actualKeys = Object.keys(actualRecord);
    const expectedKeys = Object.keys(expectedRecord);
    if (actualKeys.join(",") !== expectedKeys.join(",")) {
      throw new Error(
        `${path}: expected keys ${expectedKeys.join(",")}, got ${actualKeys.join(",")}`,
      );
    }
    for (const key of expectedKeys) {
      compare(actualRecord[key], expectedRecord[key], `${path}.${key}`);
    }
    return;
  }
  if (actual !== expected) {
    throw new Error(`${path}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

for (const fixture of fixtures.cases) {
  const actual = compositionSceneGeometry(
    fixture.composition as unknown as CompositionT,
  );
  compare(actual, fixture.expected, fixture.name);
}

const rasterEligibility = [
  {
    name: "imported raster",
    layer: { kind: "raster", display_mode: "raster", pathfinding_style: {} },
    expected: true,
  },
  {
    name: "blank pathfinding layer",
    layer: {
      kind: "pathfinding",
      display_mode: "pathfinding",
      pathfinding_style: {},
    },
    expected: false,
  },
  {
    name: "generated pathfinding-only raster layer",
    layer: {
      kind: "raster",
      display_mode: "pathfinding",
      pathfinding_style: { enabled: true },
    },
    expected: false,
  },
  {
    name: "vector pathfinding layer asking for both",
    layer: {
      kind: "pathfinding",
      display_mode: "both",
      pathfinding_style: { enabled: true },
    },
    expected: false,
  },
  {
    name: "generator",
    layer: {
      kind: "generate",
      display_mode: "pathfinding",
      pathfinding_style: {},
    },
    expected: false,
  },
  {
    name: "imported SVG or Cavalry",
    layer: {
      kind: "svg",
      display_mode: "pathfinding",
      pathfinding_style: {},
    },
    expected: false,
  },
] as const;

for (const testCase of rasterEligibility) {
  const actual = layerShowsRaster(
    testCase.layer as unknown as CompositionT["layers"][number],
  );
  if (actual !== testCase.expected) {
    throw new Error(
      `${testCase.name}: expected raster eligibility ${testCase.expected}, got ${actual}`,
    );
  }
}

console.log("scene geometry conformance ok");
