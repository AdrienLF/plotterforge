import { join } from "path";
import { test, expect, ASSETS, gotoApp, importImage, runPathFinding, waitForBoot } from "./fixtures";

// Stories A1 (new project) + B1 (import raster) + C2 (run path finding).
test("A1+B1+C2: new project, import image, run path finding", async ({ page }) => {
  await gotoApp(page);

  // A1 — create a project via the Project menu, which opens the project
  // browser already asking for a name. Creating it re-runs boot(); wait for
  // that to settle before importing, or boot's applyProject() races the
  // upload and resets imageUrl back to null.
  await page.getByRole("button", { name: "Project" }).click();
  const booted = waitForBoot(page);
  await page.getByRole("button", { name: "New project…" }).click();
  await page.getByLabel("New project name").fill("E2E Smoke");
  await page.getByLabel("New project name").press("Enter");
  await expect(page.locator(".menubar")).toContainText("E2E Smoke");
  await booted;

  // B1 — import the sample raster.
  await importImage(page, join(ASSETS, "sample.png"));
  await expect(page.locator(".menubar")).toContainText("sample.png");

  // C2 — run path finding; StatusBar reports shapes and the SVG renders.
  await runPathFinding(page);
  await expect(page.locator(".status")).toContainText("shapes");
  await expect(page.locator(".area-viewport svg").first()).toBeVisible();
});

// Replaces the old tests/test_frontend_contracts.py source-regex assertions on
// App.svelte's onMount body. The rule is that boot() finishes loading state
// before the SSE stream opens — if the stream connects first, an early 'proc'
// or 'state' event lands on a half-initialised store. Asserted on the wire
// rather than by grepping for `api.boot()` above `connectStream()`.
test("boot completes its API loads before opening the event stream", async ({ page }) => {
  // GET /api/versions is boot()'s trailing request, so it marks "boot finished".
  // Don't call waitForBoot() here: gotoApp() has already awaited boot, and
  // waitForBoot waits for a *future* response that will never arrive.
  const order: string[] = [];
  page.on("request", (r) => {
    const url = r.url();
    if (url.includes("/api/stream")) order.push("stream");
    else if (url.includes("/api/versions") && r.method() === "GET") order.push("boot-end");
  });

  await gotoApp(page);
  await expect.poll(() => order.includes("stream"), { timeout: 15_000 }).toBe(true);

  expect(order).toContain("boot-end");
  expect(order.indexOf("boot-end")).toBeLessThan(order.indexOf("stream"));
  // Exactly one stream connection — a second would mean a duplicate subscriber.
  expect(order.filter((k) => k === "stream")).toHaveLength(1);
});
