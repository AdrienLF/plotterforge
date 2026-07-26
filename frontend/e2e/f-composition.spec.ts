import { readFileSync } from "fs";
import { join } from "path";
import { test, expect, ASSETS, freshProject, gotoApp, gotoStep, waitForComposition } from "./fixtures";

/** Set up a project with one generated PF layer; returns the layer id. */
async function setupOneLayer(request: any, baseURL: string, name: string): Promise<string> {
  await freshProject(request, baseURL, name);
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  const add = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })).json();
  const id: string = add.composition.layers.at(-1).id;
  await request.post(`${baseURL}/api/composition/layers/${id}/pathfinding/generate`, {
    data: { pfm_id: "spiral", params: {} },
  });
  return id;
}

// F1: reordering layers with ↑/↓ changes z-order in the composition.
test("F1: layer ↑/↓ buttons reorder the layer list", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E F1");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  // Add two layers: A then B (B ends up on top visually / higher index).
  const addA = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: { name: "Layer A" } })).json();
  await request.post(`${baseURL}/api/composition/add-layer`, { data: { name: "Layer B" } });

  await gotoApp(page);

  // Composition panel renders layers top-first (reversed), so B is shown first.
  const layers = page.locator(".layer");
  await expect(layers.first()).toContainText("Layer B");
  await expect(layers.nth(1)).toContainText("Layer A");

  // Click ↓ on Layer B (top slot) to move it below A.
  await page.locator(".layer", { hasText: "Layer B" }).locator('button[title="Move down"]').click();

  // Order should now be A on top, B below.
  await expect(layers.first()).toContainText("Layer A", { timeout: 10_000 });
  await expect(layers.nth(1)).toContainText("Layer B");
});

// F2: unchecking a layer's visibility disables Export and Plot when no layers remain visible.
test("F2: hiding the only layer disables Export and Plot", async ({ page, request, baseURL }) => {
  const id = await setupOneLayer(request, baseURL!, "E2E F2");
  await gotoApp(page);

  // Layer is visible by default → Export SVG is enabled.
  await page.getByRole("button", { name: "File" }).click();
  await expect(page.getByRole("button", { name: "Export SVG" })).toBeEnabled();
  // Close the menu.
  await page.keyboard.press("Escape");

  // Hide *every* layer. The project has two — POST /api/image creates a raster
  // layer before add-layer adds the pathfinding one — so unchecking only the
  // first (as this test used to) leaves one visible and Plot correctly stays
  // enabled. hasVisibleLayers is false only when none are visible.
  const boxes = page.locator(".layer input[type='checkbox']");
  for (let i = await boxes.count(); i > 0; i--) await boxes.nth(i - 1).uncheck();

  // All layers hidden → Export and Plot are now disabled.
  await expect(page.locator('button[title="Plot"]')).toBeDisabled({ timeout: 5_000 });
  await page.getByRole("button", { name: "File" }).click();
  await expect(page.getByRole("button", { name: "Export SVG" })).toBeDisabled();
});

// F7: duplicate creates a copy; delete removes it.
test("F7: duplicate and delete layer", async ({ page, request, baseURL }) => {
  const id = await setupOneLayer(request, baseURL!, "E2E F7");
  await gotoApp(page);

  const before = await page.locator(".layer").count();

  // Duplicate the layer.
  await page.locator(".layer").first().locator('button[title="Duplicate"]').click();
  await expect(page.locator(".layer")).toHaveCount(before + 1, { timeout: 10_000 });
  // The copy's name ends with " copy".
  const copy = page.locator(".layer").filter({ hasText: "copy" }).first();
  await expect(copy).toContainText("copy");

  // Delete the copy.
  await copy.locator('button[title="Delete"]').click();
  await expect(page.locator(".layer")).toHaveCount(before, { timeout: 10_000 });
  await expect(page.locator(".layer").first()).not.toContainText("copy");
});

test("deleting the last raster layer leaves an empty canvas", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E delete final raster");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: {
        name: "sample.png",
        mimeType: "image/png",
        buffer: readFileSync(join(ASSETS, "sample.png")),
      },
    },
  });
  await gotoApp(page);

  await expect(page.locator(".layer")).toHaveCount(1);
  await expect(page.locator(".layer-raster")).toBeVisible();
  const thumbnail = page.locator(".layer .raster-thumbnail");
  await expect(thumbnail).toBeVisible();
  await expect
    .poll(() => thumbnail.evaluate((image: HTMLImageElement) => image.naturalWidth))
    .toBeGreaterThan(0);
  const frame = page.locator(".layer-thumbnail");
  const frameBox = await frame.boundingBox();
  expect(frameBox).not.toBeNull();
  expect(frameBox!.width / frameBox!.height).toBeCloseTo(297 / 420, 2);
  await expect(frame).not.toHaveClass(/empty/);
  expect(
    await frame.evaluate((element) => getComputedStyle(element).backgroundImage),
  ).toBe("none");
  await page.locator(".layer").locator('button[title="Delete"]').click();

  await expect(page.locator(".layer")).toHaveCount(0);
  await expect(page.locator(".source-frame")).toHaveCount(0);
  await expect(page.locator(".page .placeholder")).toHaveText(
    "Import an image to begin",
  );

  // The imported bytes belonged to that layer; no project-global fallback is
  // allowed to survive its deletion.
  expect((await request.get(`${baseURL}/api/source-image`)).status()).toBe(404);
});

test("deleting a raster then adding path finding cannot restore its image", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E raster ownership lifecycle");
  const upload = await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: {
        name: "sample.png",
        mimeType: "image/png",
        buffer: readFileSync(join(ASSETS, "sample.png")),
      },
    },
  });
  const rasterLayerId = (await upload.json()).layer_id;
  await gotoApp(page);

  await page.locator(".layer").locator('button[title="Delete"]').click();
  await expect(page.locator(".layer-raster")).toHaveCount(0);
  await page.getByRole("button", { name: "＋ Path finding" }).click();

  await expect(page.locator(".layer")).toHaveCount(1);
  await expect(page.locator(".layer-raster")).toHaveCount(0);
  await expect(page.locator(".raster-thumbnail")).toHaveCount(0);
  await expect(page.locator(".source-frame")).toHaveCount(0);

  const composition = await waitForComposition(
    request,
    baseURL!,
    (candidate) =>
      candidate.layers.length === 1 &&
      candidate.layers[0]?.kind === "pathfinding",
    "wait for the blank pathfinding layer",
  );
  const pathfindingLayerId = composition.layers[0].id;
  expect(
    (
      await request.get(
        `${baseURL}/api/composition/layers/${pathfindingLayerId}/raster`,
      )
    ).status(),
  ).toBe(404);
  expect(
    (
      await request.get(
        `${baseURL}/api/composition/layers/${rasterLayerId}/raster`,
      )
    ).status(),
  ).toBe(404);
  expect((await request.get(`${baseURL}/api/source-image`)).status()).toBe(404);

  await page.getByRole("button", { name: "Apply / Regenerate" }).click();
  await expect(page.locator(".status .log")).toContainText(
    "This layer has no raster source",
  );
  const afterApply = await waitForComposition(
    request,
    baseURL!,
    (candidate) => candidate.layers[0]?.id === pathfindingLayerId,
    "read the blank pathfinding layer after Apply",
  );
  expect(afterApply.layers[0].image_path).toBe("");
  expect(afterApply.layers[0].svg).not.toMatch(/<(?:path|line|circle)\b/);
});

test("undoing raster deletion restores the raster layer and canvas", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E undo raster deletion");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: {
        name: "sample.png",
        mimeType: "image/png",
        buffer: readFileSync(join(ASSETS, "sample.png")),
      },
    },
  });
  await gotoApp(page);

  await page.locator(".layer").locator('button[title="Delete"]').click();
  await expect(page.locator(".layer")).toHaveCount(0);
  await page.getByRole("button", { name: "Edit" }).click();
  await page.getByRole("button", { name: /Undo layer change/ }).click();

  await expect(page.locator(".layer")).toHaveCount(1);
  await expect(page.locator(".layer-raster")).toBeVisible();
  await expect(page.locator(".layer .raster-thumbnail")).toBeVisible();
  await expect(page.locator(".page .placeholder")).toHaveCount(0);
  expect((await request.get(`${baseURL}/api/source-image`)).ok()).toBeTruthy();
});

// F3: X/Y numeric inputs move the layer without forcing it back onto the page.
test("F3: layer position persists beyond the page boundary", async ({ page, request, baseURL }) => {
  const id = await setupOneLayer(request, baseURL!, "E2E F3");
  await gotoApp(page);
  await gotoStep(page, "Compose");

  // Select the layer so position controls appear.
  await page.locator(".layer .pick").first().click();
  await expect(page.locator("#layer-x")).toBeVisible({ timeout: 5_000 });

  // Note the current x from API before changing.
  const before = await (await request.get(`${baseURL}/api/composition`)).json();
  const xBefore: number = before.composition.layers.find((l: { id: string }) => l.id === id)?.x ?? 0;

  // Negative placement is deliberate: the working viewport allows overflow
  // while export applies the physical page clip.
  await page.locator("#layer-x").fill("-25");
  await page.locator("#layer-x").press("Tab");

  const moved = await waitForComposition(
    request,
    baseURL!,
    (composition) =>
      composition.layers.find((layer) => layer.id === id)?.x === -25,
    "wait for off-page layer placement",
  );
  const xAfter = moved.layers.find((layer) => layer.id === id)?.x;
  expect(xAfter).toBe(-25);
  expect(xAfter).not.toBeCloseTo(xBefore, 0);
});

test("Cavalry button creates an armed selected layer", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E Cavalry layer");
  await gotoApp(page);

  await page.getByRole("button", { name: "＋ Cavalry", exact: true }).click();
  const composition = await waitForComposition(
    request,
    baseURL!,
    (value) =>
      value.layers.length === 1 &&
      value.layers[0].source?.bridge === "cavalry" &&
      value.selected_layer_id === value.layers[0].id,
    "wait for armed Cavalry layer",
  );

  expect(composition.layers[0].source.live).toBe(true);
  expect(composition.layers[0].source.session).toBeNull();
  await expect(page.locator(".layer")).toContainText("Cavalry 1");
});

// F4: Scale % input resizes the layer proportionally.
test("F4: scale % input resizes the layer", async ({ page, request, baseURL }) => {
  const id = await setupOneLayer(request, baseURL!, "E2E F4");
  await gotoApp(page);
  await gotoStep(page, "Compose");

  await page.locator(".layer .pick").first().click();
  await expect(page.locator("#layer-scale")).toBeVisible({ timeout: 5_000 });

  // Halve the size.
  await page.locator("#layer-scale").fill("50");
  await page.locator("#layer-scale").press("Tab");

  await page.waitForTimeout(300);
  const { composition } = await (await request.get(`${baseURL}/api/composition`)).json();
  const layer = composition.layers.find((l: { id: string }) => l.id === id);
  expect(layer?.scale).toBeCloseTo(0.5, 2);
});

// F5: "To content" sets a crop rect on the layer; "Reset" clears it.
test("F5: crop 'To content' sets crop rect; Reset clears it", async ({ page, request, baseURL }) => {
  const id = await setupOneLayer(request, baseURL!, "E2E F5");
  await gotoApp(page);
  await gotoStep(page, "Compose");

  // Select the layer so the X/Y/scale/crop controls appear.
  await page.locator(".layer .pick").first().click();
  await expect(page.locator("#layer-x")).toBeVisible({ timeout: 5_000 });

  // "To content" tightens the crop to the SVG geometry bounding box.
  await page.getByRole("button", { name: "To content" }).click();

  const cropped = await waitForComposition(
    request,
    baseURL!,
    (composition) => composition.layers.find((layer) => layer.id === id)?.crop != null,
    "wait for crop-to-content",
    10_000,
  );
  const layer = cropped.layers.find((layer) => layer.id === id);
  expect(layer?.crop, "'To content' should set a non-null crop rect").not.toBeNull();

  // "Reset" button appears after a crop is applied.
  await expect(page.getByRole("button", { name: "Reset" })).toBeVisible({ timeout: 3_000 });
  await page.getByRole("button", { name: "Reset" }).click();

  const reset = await waitForComposition(
    request,
    baseURL!,
    (composition) => composition.layers.find((layer) => layer.id === id)?.crop === null,
    "wait for crop reset",
    10_000,
  );
  const l2 = reset.layers.find((layer) => layer.id === id);
  expect(l2?.crop, "Reset should clear the crop back to null").toBeNull();
});
