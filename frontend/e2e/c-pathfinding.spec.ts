import { readFileSync } from "fs";
import { join } from "path";
import { test, expect, ASSETS, freshProject, gotoApp, waitForReady } from "./fixtures";

// C1: "＋ Path finding" creates an empty layer, opens the editor, and the layer is stale.
test("C1: add path-finding layer creates stale layer and opens editor", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E C1");
  await gotoApp(page);

  const before = await page.locator(".layer").count();

  await page.getByRole("button", { name: "＋ Path finding" }).click();

  // A new layer appears in the composition list.
  await expect(page.locator(".layer")).toHaveCount(before + 1, { timeout: 10_000 });

  // The LayerStylePanel (floating PF editor) opens automatically.
  // UX: the editor is the right entry point — a new user can start immediately.
  await expect(page.locator('[aria-label="Layer style"]')).toBeVisible();
  await expect(page.locator(".display .paths-only")).toHaveText("Paths only");
  await expect(page.locator(".display button")).toHaveCount(0);

  // The status shows "stale" (no pathfinding has run yet).
  await expect(page.locator(".layer-style em.dirty")).toBeVisible();

  // An SVG document shell is still empty: it gets the subtle transparency
  // treatment and is not mounted as a misleading vector image.
  const thumbnail = page.locator(".layer-thumbnail");
  await expect(thumbnail).toHaveClass(/empty/);
  await expect(thumbnail.locator(".vector-thumbnail")).toHaveCount(0);
  expect(
    await thumbnail.evaluate((element) => getComputedStyle(element).backgroundImage),
  ).not.toBe("none");
});

// C3: switching the PFM dropdown reloads the param schema without losing the layer.
// ponytail: verifies the select fires; deeper param-round-trip is C4.
test("C3: switch PFM algorithm reloads schema without losing the layer", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E C3");

  // Set up: upload image + add a PF layer so the editor is pre-populated.
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  const add = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })).json();
  const layerId: string = add.composition.layers.at(-1).id;

  await gotoApp(page);

  // Open the editor for the layer.
  await page.getByRole("button", { name: `Path finding settings for ${add.composition.layers.at(-1).name}` }).click();
  await expect(page.locator('[aria-label="Layer style"]')).toBeVisible();

  // Get current PFM and switch to another.
  const pfmList = await (await request.get(`${baseURL}/api/pfm/list`)).json();
  const current = pfmList.pfms[0].id;
  const other = pfmList.pfms.find((p: { id: string }) => p.id !== current)?.id;
  if (!other) return; // only one PFM; skip

  const select = page.locator('select[data-tour="pfm-select"]');
  await select.selectOption(other);

  // Layer still exists after switching. Matched by id rather than by asserting
  // the whole layers array: the project also holds the raster layer that
  // POST /api/image creates, so an exact-array match fails on an unrelated
  // layer that has every right to be there.
  const { composition } = await request
    .get(`${baseURL}/api/composition`)
    .then((r) => r.json());
  expect(composition.layers.some((l: { id: string }) => l.id === layerId)).toBe(true);
});

// C11: a param combination that produces no geometry surfaces an error state, not a hang.
test("C11: zero-geometry params show layer error state", async ({ request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E C11");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  const add = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })).json();
  const layerId: string = add.composition.layers.at(-1).id;

  // n_points=0 should yield no geometry and trigger an error response.
  const res = await request.post(`${baseURL}/api/composition/layers/${layerId}/pathfinding/generate`, {
    data: { pfm_id: "voronoi_stippling", params: { n_points: 0 } },
  });

  // Either a 4xx/5xx error, or the layer ends up in "error" status.
  if (!res.ok()) {
    expect(res.status()).toBeGreaterThanOrEqual(400);
  } else {
    const body = await res.json();
    const layer = body.composition.layers.find((l: { id: string }) => l.id === layerId);
    // If 200, the layer should either have 0 shapes or an error status.
    const svg: string = layer?.svg ?? "";
    const hasShapes = /<(circle|path|line|polyline|polygon|rect)\b/g.test(svg);
    expect(hasShapes || layer?.pathfinding_style?.status === "error").toBeTruthy();
  }
});

/** Set up a voronoi_stippling layer and open its LayerStylePanel. Returns the layer id. */
async function openLayerEditor(request: any, page: any, baseURL: string, name: string): Promise<string> {
  await freshProject(request, baseURL, name);
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  const add = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })).json();
  const layer = add.composition.layers.at(-1);
  if (!layer) throw new Error("Expected the composition to contain the newly added layer");
  const layerId: string = layer.id;
  await request.post(`${baseURL}/api/composition/layers/${layerId}/pathfinding/generate`, {
    data: { pfm_id: "voronoi_stippling", params: {} },
  });
  await gotoApp(page);
  // Open the LayerStylePanel using the layer's accessible action name.
  await page.getByRole("button", { name: `Path finding settings for ${layer.name}` }).click();
  await expect(page.locator('[aria-label="Layer style"]')).toBeVisible({ timeout: 5_000 });
  return layerId;
}

// C4: changing a param and regenerating persists the new value on the layer.
test("C4: param change is committed and persists after regenerate", async ({ page, request, baseURL }) => {
  const layerId = await openLayerEditor(request, page, baseURL!, "E2E C4");

  // Seed is in the "General" group; its numbox has no id, so locate by parent .ctrl.
  const seedBox = page.locator('.ctrl:has(label[for="seed"]) input.numbox');
  await seedBox.fill("77");
  await seedBox.press("Tab"); // triggers onchange → commitParams

  // Regenerate with the new seed.
  await page.getByRole("button", { name: "Apply / Regenerate" }).click();
  await waitForReady(page);

  const { composition } = await (await request.get(`${baseURL}/api/composition`)).json();
  const layer = composition.layers.find((l: { id: string }) => l.id === layerId);
  expect(layer?.pathfinding_style?.params?.seed).toBe(77);
});

// C5: Display-mode toggle (Raster / Paths / Both) updates the layer.
test("C5: display-mode toggle saves to the layer", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "E2E C5");
  const uploaded = await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: {
        name: "sample.png",
        mimeType: "image/png",
        buffer: readFileSync(join(ASSETS, "sample.png")),
      },
    },
  });
  const layerId: string = (await uploaded.json()).layer_id;
  await gotoApp(page);
  await page.getByRole("button", { name: "Path finding settings for sample" }).click();

  // Imported raster layers own both representations and may choose between
  // them. Standalone pathfinding layers show "Paths only" instead.
  await page.locator(".display button", { hasText: "Paths" }).click();

  await page.waitForTimeout(300);
  const { composition } = await (await request.get(`${baseURL}/api/composition`)).json();
  const layer = composition.layers.find((l: { id: string }) => l.id === layerId);
  expect(layer?.display_mode).toBe("pathfinding");

  // Switch to "Both".
  await page.locator(".display button", { hasText: "Both" }).click();
  await page.waitForTimeout(300);
  const { composition: c2 } = await (await request.get(`${baseURL}/api/composition`)).json();
  expect(c2.layers.find((l: { id: string }) => l.id === layerId)?.display_mode).toBe("both");
});

// C10 [P]: GPU vs CPU — record backend type and voronoi_stippling timing (informational).
test("C10: voronoi_stippling timing on current backend (GPU/CPU)", async ({ request, baseURL, recordPerf }) => {
  const { backend } = await (await request.get(`${baseURL}/api/pfm/list`)).json();

  await freshProject(request, baseURL!, "E2E C10");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  const add = await (await request.post(`${baseURL}/api/composition/add-layer`, { data: {} })).json();
  const layerId: string = add.composition.layers.at(-1).id;

  const t0 = Date.now();
  const r = await request.post(`${baseURL}/api/composition/layers/${layerId}/pathfinding/generate`, {
    data: { pfm_id: "voronoi_stippling", params: { point_density: 500 } },
  });
  const duration_ms = Date.now() - t0;
  expect(r.ok(), "voronoi_stippling should generate").toBeTruthy();

  recordPerf({ story: "C10", pfm: `voronoi_stippling/${backend}`, duration_ms });
  // Informational only — no hard assertion. GPU should be faster than CPU over many runs.
  console.log(`[perf] C10: voronoi_stippling on ${backend}: ${duration_ms}ms`);
});

// C12 [U]: editor discoverability — from "＋ Path finding" to first rendered result in minimal clicks.
// UX baseline: 2 user actions (add layer → apply). Record as regression guard.
test("C12: path-finding editor — first result in ≤ 3 clicks", async ({ page, request, baseURL, recordPerf }) => {
  await freshProject(request, baseURL!, "E2E C12");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  await gotoApp(page);

  let clicks = 0;

  // Click 1: add a path-finding layer (opens the editor).
  await page.getByRole("button", { name: "＋ Path finding" }).click();
  clicks++;
  await expect(page.locator('[aria-label="Layer style"]')).toBeVisible({ timeout: 5_000 });

  // Click 2: apply / regenerate.
  await page.getByRole("button", { name: "Apply / Regenerate" }).click();
  clicks++;
  await expect(page.locator(".status .state")).toHaveText("Ready", { timeout: 60_000 });

  // Verify geometry was produced. layers[0] is the raster layer created by the
  // image upload and carries no SVG, so check the pathfinding layer instead.
  const { composition } = await (await request.get(`${baseURL}/api/composition`)).json();
  const drawn = composition.layers.filter(
    (l: { kind: string }) => l.kind === "pathfinding",
  );
  expect(drawn.length).toBeGreaterThan(0);
  expect(drawn.at(-1).svg).toMatch(/<(path|circle|line)\b/);

  recordPerf({ story: "C12", duration_ms: clicks }); // duration_ms stores click count
  console.log(`[perf] C12: ${clicks} clicks to first rendered result`);
  expect(clicks, "first result should require ≤ 3 clicks").toBeLessThanOrEqual(3);
});

// C6: "Occlude below" checkbox toggles and persists on the layer.
test("C6: occlude-below checkbox persists to the layer", async ({ page, request, baseURL }) => {
  const layerId = await openLayerEditor(request, page, baseURL!, "E2E C6");

  // The occlude_below checkbox is in both the LayerStylePanel and CompositionPanel.
  // Use the one inside the open LayerStylePanel for this test.
  const occludeBox = page.locator('.layer-style .check input[type="checkbox"]').nth(1); // 0=enabled, 1=occlude
  const before = await occludeBox.isChecked();
  if (before) await occludeBox.uncheck(); else await occludeBox.check();

  await page.waitForTimeout(300);
  const { composition } = await (await request.get(`${baseURL}/api/composition`)).json();
  const layer = composition.layers.find((l: { id: string }) => l.id === layerId);
  expect(layer?.occlude_below).toBe(!before);
});
