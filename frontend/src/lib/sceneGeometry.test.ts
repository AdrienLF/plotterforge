import fixtures from "./fixtures/scene-geometry.json";
import { compositionSceneGeometry } from "./sceneGeometry.js";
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

console.log("scene geometry conformance ok");
