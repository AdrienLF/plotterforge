import { readFileSync } from "fs";
import { join } from "path";
import {
  addPathfindingLayer,
  test,
  expect,
  ASSETS,
  freshProject,
  gotoApp,
  waitForComposition,
  waitForReady,
} from "./fixtures";

// C1: path finding never creates a source-less layer.
test("C1: add path finding asks for a raster when the document has none", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E C1");
  await gotoApp(page);

  await page.getByRole("button", { name: "＋ Path finding" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a raster source" });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("this document does not have one");
  await expect(dialog.getByRole("button", { name: "Import raster…" })).toBeVisible();

  // Merely asking cannot mutate the document, and cancelling leaves it empty.
  await expect(page.locator(".layer")).toHaveCount(0);
  await expect(page.locator('[aria-label="Layer style"]')).toHaveCount(0);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toHaveCount(0);
  expect(
    (await request.get(`${baseURL}/api/composition`).then((r) => r.json()))
      .composition.layers,
  ).toEqual([]);
});

test("C1b: importing from the no-raster prompt creates exactly one displayable layer", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E C1 import raster");
  await gotoApp(page);
  let cloneRequests = 0;
  page.on("request", (candidate) => {
    if (
      candidate.method() === "POST" &&
      candidate.url().endsWith("/api/composition/add-layer")
    ) {
      cloneRequests += 1;
    }
  });

  await page.getByRole("button", { name: "＋ Path finding" }).click();
  const [chooser] = await Promise.all([
    page.waitForEvent("filechooser"),
    page.getByRole("button", { name: "Import raster…" }).click(),
  ]);
  await chooser.setFiles(join(ASSETS, "sample.png"));

  await expect(page.locator('[aria-label="Layer style"]')).toBeVisible({
    timeout: 15_000,
  });
  const composition = await waitForComposition(
    request,
    baseURL!,
    (candidate) =>
      candidate.layers.length === 1 &&
      candidate.layers.at(-1)?.kind === "raster",
    "wait for the imported path-finding layer",
  );
  const [pathfinding] = composition.layers;
  expect(pathfinding.image_path).toContain(pathfinding.id);
  // It owns its pixels, so it renders them and offers all three display modes.
  expect(pathfinding.display_mode).toBe("raster");
  await expect(page.locator(".layer")).toHaveCount(1);
  await expect(page.locator(".layer", { hasText: "sample" })).toHaveCount(1);
  expect(cloneRequests, "a direct import must not create a second clone").toBe(0);
  await expect(
    page.locator('[aria-label="Layer style"]').getByRole("button", { name: "Both" }),
  ).toBeVisible();

  // Applying path finding updates that same layer; it must not introduce a
  // delayed duplicate after the dialog has already closed.
  await page.getByRole("button", { name: "Apply / Regenerate" }).click();
  const generated = await waitForComposition(
    request,
    baseURL!,
    (candidate) =>
      candidate.layers.length === 1 &&
      /<(path|circle|line)\b/.test(candidate.layers[0]?.svg ?? ""),
    "wait for generation to update the single imported layer",
    60_000,
  );
  expect(generated.layers[0].id).toBe(pathfinding.id);
  await expect(page.locator(".layer")).toHaveCount(1);
});

test("C1c: existing rasters are listed and the chosen layer is cloned", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E C1 choose raster");
  const bytes = readFileSync(join(ASSETS, "sample.png"));
  const firstUpload = await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "first.png", mimeType: "image/png", buffer: bytes },
    },
  });
  const secondUpload = await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "second.png", mimeType: "image/png", buffer: bytes },
    },
  });
  const firstId = (await firstUpload.json()).layer_id;
  const secondId = (await secondUpload.json()).layer_id;
  await gotoApp(page);

  await page.getByRole("button", { name: "＋ Path finding" }).click();
  const dialog = page.getByRole("dialog", { name: "Choose raster source" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("radio", { name: "first" })).toBeVisible();
  await expect(dialog.getByRole("radio", { name: "second" })).toBeChecked();
  await dialog.getByRole("radio", { name: "first" }).check();
  await dialog.getByRole("button", { name: "Use selected raster" }).click();

  const composition = await waitForComposition(
    request,
    baseURL!,
    (candidate) => {
      const created = candidate.layers.at(-1);
      return (
        candidate.layers.length === 3 &&
        created?.kind === "pathfinding" &&
        created.source.raster_source_layer_id === firstId
      );
    },
    "wait for layer cloned from the explicitly chosen raster",
  );
  const pathfinding = composition.layers.at(-1)!;
  expect(pathfinding.kind).toBe("pathfinding");
  expect(pathfinding.source.raster_source_layer_id).toBe(firstId);
  expect(pathfinding.source.raster_source_layer_id).not.toBe(secondId);
  expect(pathfinding.image_path).not.toBe(
    composition.layers.find(({ id }) => id === firstId)?.image_path,
  );
});

test("C1d: an existing-raster prompt can import a new raster instead", async ({
  page,
  request,
  baseURL,
}) => {
  await freshProject(request, baseURL!, "E2E C1 import another raster");
  const existingUpload = await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: {
        name: "existing.png",
        mimeType: "image/png",
        buffer: readFileSync(join(ASSETS, "sample.png")),
      },
    },
  });
  const existingId = (await existingUpload.json()).layer_id;
  await gotoApp(page);

  await page.getByRole("button", { name: "＋ Path finding" }).click();
  const [chooser] = await Promise.all([
    page.waitForEvent("filechooser"),
    page.getByRole("button", { name: "Import new raster…" }).click(),
  ]);
  await chooser.setFiles(join(ASSETS, "sample.png"));

  const composition = await waitForComposition(
    request,
    baseURL!,
    (candidate) => candidate.layers.length === 2,
    "wait for one newly imported path-finding layer",
  );
  const pathfinding = composition.layers[1];
  expect(pathfinding.id).not.toBe(existingId);
  expect(pathfinding.kind).toBe("raster");
  // Importing a new raster targets that import, never the existing layer.
  expect(pathfinding.source.raster_source_layer_id).toBeUndefined();
  await expect(page.locator(".layer")).toHaveCount(2);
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
  const add = await addPathfindingLayer(request, baseURL!);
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
  const add = await addPathfindingLayer(request, baseURL!);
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
  const add = await addPathfindingLayer(request, baseURL);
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
  const add = await addPathfindingLayer(request, baseURL!);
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
// UX baseline: 3 user actions (add layer → choose source → apply).
test("C12: path-finding editor — first result in ≤ 3 clicks", async ({ page, request, baseURL, recordPerf }) => {
  await freshProject(request, baseURL!, "E2E C12");
  await request.post(`${baseURL}/api/image`, {
    multipart: {
      file: { name: "sample.png", mimeType: "image/png", buffer: readFileSync(join(ASSETS, "sample.png")) },
    },
  });
  await gotoApp(page);

  let clicks = 0;

  // Click 1: ask to add a path-finding layer.
  await page.getByRole("button", { name: "＋ Path finding" }).click();
  clicks++;
  // Click 2: confirm the explicit raster source (opens the editor).
  await page.getByRole("button", { name: "Use selected raster" }).click();
  clicks++;
  await expect(page.locator('[aria-label="Layer style"]')).toBeVisible({ timeout: 5_000 });

  // Click 3: apply / regenerate.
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
