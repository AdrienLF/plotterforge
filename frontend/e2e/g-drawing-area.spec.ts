import { test, expect, freshProject, gotoApp, ASSETS } from "./fixtures";
import { readFileSync } from "fs";
import { join } from "path";

// G1: selecting a preset from the Drawing Area panel persists width/height.
test("G1: area preset sets width and height via API", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E G1");
  await gotoApp(page);

  // Drawing Area panel is collapsed by default in the pathfinding step.
  await page.getByRole("button", { name: "Drawing Area" }).click();

  // Fetch presets to avoid hard-coding dimensions.
  const { presets } = await (await request.get(`${baseURL}/api/area`)).json();
  const [expectedW, expectedH] = presets["A4"] as [number, number];

  // The preset select is uniquely identified by its A4 option.
  await page.locator('select:has(option[value="A4"])').selectOption("A4");

  await page.waitForTimeout(300);
  const { area } = await (await request.get(`${baseURL}/api/area`)).json();
  expect(area.width).toBeCloseTo(expectedW, 0);
  expect(area.height).toBeCloseTo(expectedH, 0);
});

// G2: padding inputs save to the backend.
test("G2: padding left input saves to area settings", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E G2");
  await gotoApp(page);

  await page.getByRole("button", { name: "Drawing Area" }).click();

  // The four padding inputs live inside .grid4 (L/R/T/B order).
  const padInputs = page.locator(".grid4 input");
  await padInputs.first().fill("15");
  await padInputs.first().press("Tab"); // triggers onchange → api.saveArea()

  await page.waitForTimeout(300);
  const { area } = await (await request.get(`${baseURL}/api/area`)).json();
  expect(area.pad_left).toBe(15);
});

// G3: pen width (mm) setting persists to the backend.
test("G3: pen width input saves to area settings", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E G3");
  await gotoApp(page);
  await page.getByRole("button", { name: "Drawing Area" }).click();

  // Pen width input is identified by its label text.
  const pwLabel = page.locator('label', { hasText: "Pen width (mm)" });
  // Its sibling input is right after the label inside the same .f container.
  const pwInput = page.locator(".f").filter({ has: pwLabel }).locator("input");
  await pwInput.fill("0.5");
  await pwInput.press("Tab");

  await page.waitForTimeout(300);
  const { area } = await (await request.get(`${baseURL}/api/area`)).json();
  expect(area.pen_width_mm).toBeCloseTo(0.5, 3);
});

// G4: clipping mode select persists to the backend.
test("G4: clipping mode saves to area settings", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E G4");
  await gotoApp(page);
  await page.getByRole("button", { name: "Drawing Area" }).click();

  // Clipping select has options drawing/page/none.
  await page.locator('select:has(option[value="page"])').selectOption("page");

  await page.waitForTimeout(300);
  const { area } = await (await request.get(`${baseURL}/api/area`)).json();
  expect(area.clipping).toBe("page");
});

// G5 (UX inventory): changing page preset after layers exist doesn't destroy layers.
test("G5: switching page preset preserves existing layers", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E G5");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  const add = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })).json();
  const layerId: string = add.composition.layers.at(-1).id;
  await request.post(`${baseURL}/api/composition/layers/${layerId}/pathfinding/generate`, {
    data: { pfm_id: "spiral", params: {} },
  });

  // Two layers exist here, not one: POST /api/image creates a raster layer of
  // its own, then add-layer adds the pathfinding layer. This test used to
  // hard-code `toBe(1)` from before raster layers existed, which made it fail
  // for a reason unrelated to what it is checking. Compare against the actual
  // starting count — "preserves existing layers" is the property that matters.
  const before = (
    await (await request.get(`${baseURL}/api/composition`)).json()
  ).composition.layers.length;

  await gotoApp(page);
  await page.getByRole("button", { name: "Drawing Area" }).click();
  await page.locator('select:has(option[value="A4"])').selectOption("A5");
  await page.waitForTimeout(300);

  const { composition } = await (await request.get(`${baseURL}/api/composition`)).json();
  expect(composition.layers.length).toBe(before);
  expect(composition.layers.some((l: { id: string }) => l.id === layerId)).toBe(true);
});

// G6: custom number steppers reserve space for slim controls and expose the
// complete current value through the input title.
test("G6: number fields use readable custom steppers", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E G6");
  await gotoApp(page);
  await page.getByRole("button", { name: "Drawing Area" }).click();

  const paddingSteppers = page.locator(".grid4 .numstep");
  await expect(paddingSteppers).toHaveCount(4);

  const firstStepper = paddingSteppers.first();
  const input = firstStepper.locator("input");
  const increase = firstStepper.getByRole("button", { name: "Increase" });
  await expect(input).toHaveAttribute("title", "0");
  await increase.click();

  await expect(input).toHaveValue("1");
  await expect(input).toHaveAttribute("title", "1");
  const rightPadding = await input.evaluate((element) =>
    Number.parseFloat(getComputedStyle(element).paddingRight),
  );
  expect(rightPadding).toBeGreaterThanOrEqual(15);

  await expect.poll(async () => {
    const { area } = await (await request.get(`${baseURL}/api/area`)).json();
    return area.pad_left;
  }).toBe(1);
});

// G7: the page the user picks is the page that gets exported.
//
// Before page unification the Drawing Area preset only drove generation
// sizing: composition.page was never written by anything and stayed at its A3
// default, so the viewport and the exported SVG ignored the choice entirely.
// Picking A4 here must move all three together.
test("G7: drawing area preset drives composition page and export size", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E G7");
  // Export needs something visible to draw, so give the project a real layer.
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: {
        name: "sample.png",
        mimeType: "image/png",
        buffer: readFileSync(join(ASSETS, "sample.png")),
      },
    },
  });
  const add = await (
    await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })
  ).json();
  const layerId: string = add.composition.layers.at(-1).id;
  await request.post(
    `${baseURL}/api/composition/layers/${layerId}/pathfinding/generate`,
    { data: { pfm_id: "spiral", params: {} } },
  );

  await gotoApp(page);
  await page.getByRole("button", { name: "Drawing Area" }).click();

  const { presets } = await (await request.get(`${baseURL}/api/area`)).json();
  const [a4w, a4h] = presets["A4"] as [number, number];

  await page.locator('select:has(option[value="A4"])').selectOption("A4");

  // The composition page follows the drawing area.
  await expect
    .poll(async () => {
      const { composition } = await (
        await request.get(`${baseURL}/api/composition`)
      ).json();
      return [Math.round(composition.page.width), Math.round(composition.page.height)];
    })
    .toEqual([Math.round(a4w), Math.round(a4h)]);

  // And so does the exported document — the half that used to stay at A3.
  const exported = await request.get(`${baseURL}/api/export`);
  expect(exported.ok(), "export should succeed").toBeTruthy();
  const svg = await exported.text();
  expect(svg).toContain(`width="${a4w}mm"`);
  expect(svg).toContain(`height="${a4h}mm"`);
});
