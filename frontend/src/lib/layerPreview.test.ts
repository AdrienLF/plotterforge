import { svgHasVisibleArtwork } from "./layerPreview.js";

const cases = [
  {
    name: "empty SVG document",
    svg: '<svg xmlns="http://www.w3.org/2000/svg" width="297" height="420"></svg>',
    expected: false,
  },
  {
    name: "metadata and definitions only",
    svg: `
      <svg xmlns="http://www.w3.org/2000/svg">
        <metadata>PlotterForge</metadata>
        <defs><path id="shape" d="M0 0L1 1"/></defs>
      </svg>
    `,
    expected: false,
  },
  {
    name: "namespaced generated path",
    svg: '<svg><svg:path d="M0 0L1 1"/></svg>',
    expected: true,
  },
  {
    name: "basic shape",
    svg: '<svg><circle cx="5" cy="5" r="2"/></svg>',
    expected: true,
  },
  {
    name: "referenced shape",
    svg: '<svg><defs><path id="shape" d="M0 0L1 1"/></defs><use href="#shape"/></svg>',
    expected: true,
  },
] as const;

for (const testCase of cases) {
  const actual = svgHasVisibleArtwork(testCase.svg);
  if (actual !== testCase.expected) {
    throw new Error(
      `${testCase.name}: expected ${testCase.expected}, got ${actual}`,
    );
  }
}

console.log("layer preview artwork detection ok");
