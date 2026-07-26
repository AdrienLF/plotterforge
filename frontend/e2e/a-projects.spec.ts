import { readFileSync } from "fs";
import { join } from "path";
import type { APIRequestContext, Page } from "@playwright/test";
import { test, expect, ASSETS, freshProject, gotoApp } from "./fixtures";

// Rename and delete live on the project browser's cards, not on the Project
// menu — these helpers get there.
async function openBrowser(page: Page) {
  await page.getByRole("button", { name: "Project" }).click();
  await page.getByRole("button", { name: "Browse projects…" }).click();
  await expect(page.getByRole("dialog", { name: "Projects" })).toBeVisible();
}

function card(page: Page, name: string) {
  return page.locator(".project-browser .card").filter({ hasText: name });
}

/** Give the current project a real vector layer, so it renders a thumbnail. */
async function drawSomething(request: APIRequestContext, baseURL: string) {
  const response = await request.post(`${baseURL}/api/upload`, {
    multipart: {
      file: {
        name: "sample.svg",
        mimeType: "image/svg+xml",
        buffer: readFileSync(join(ASSETS, "sample.svg")),
      },
    },
  });
  expect(response.ok(), "upload svg layer").toBeTruthy();
}

// A2: switching project via the Project menu updates the title bar immediately.
// Names carry a per-invocation suffix: the backend allows duplicate project
// names and keeps them on disk, so a bare "Alpha" can collide with leftovers
// from an earlier attempt (strict-mode violation) or match other tests'
// projects by substring (e.g. "Lifecycle Alpha").
test("A2: switch project updates title", async ({ page, request, baseURL }) => {
  const uniq = Date.now().toString(36);
  const alpha = `Alpha ${uniq}`;
  const beta = `Beta ${uniq}`;
  await freshProject(request, baseURL!, alpha);
  await freshProject(request, baseURL!, beta);
  await gotoApp(page);
  await expect(page.locator(".menubar")).toContainText(beta);

  await page.getByRole("button", { name: "Project" }).click();
  // "Alpha …" appears without the "● " prefix (that's reserved for the current project).
  await page.locator(".items button", { hasText: alpha }).click();
  await expect(page.locator(".menubar")).toContainText(alpha, { timeout: 15_000 });
  await expect(page.locator(".menubar")).not.toContainText(beta);
});

// A9 (was A3): renaming from a card persists across a page reload.
test("A9: inline rename from a card persists across reload", async ({ page, request, baseURL }) => {
  const uniq = Date.now().toString(36);
  const before = `Before Rename ${uniq}`;
  const after = `After Rename ${uniq}`;
  await freshProject(request, baseURL!, before);
  await gotoApp(page);

  await openBrowser(page);
  await card(page, before).getByRole("button", { name: `Rename ${before}` }).click();
  const field = page.getByLabel("Project name");
  await field.fill(after);
  await field.press("Enter");

  await expect(page.locator(".menubar")).toContainText(after, { timeout: 15_000 });
  await expect(page.locator(".project-browser")).not.toContainText(before);

  await page.reload();
  await expect(page.locator(".badge")).not.toHaveText("… · …", { timeout: 20_000 });
  await expect(page.locator(".menubar")).toContainText(after);
});

// A10 (was A4): deleting from a card asks first, then switches away when the
// deleted project was the current one.
test("A10: delete from a card confirms, then another becomes current", async ({
  page,
  request,
  baseURL,
}) => {
  const uniq = Date.now().toString(36);
  const keep = `Keep Me ${uniq}`;
  const doomed = `Delete Me ${uniq}`;
  await request.post(`${baseURL}/api/projects`, { data: { name: keep } });
  await freshProject(request, baseURL!, doomed);
  await gotoApp(page);
  await expect(page.locator(".menubar")).toContainText(doomed);

  await openBrowser(page);
  const target = card(page, doomed);
  await target.getByRole("button", { name: `Delete ${doomed}` }).click();

  // Nothing is gone until the confirmation is answered.
  await expect(target).toContainText(`Delete “${doomed}”?`);
  await target.getByRole("button", { name: "Cancel" }).click();
  await expect(target).toBeVisible();

  await target.getByRole("button", { name: `Delete ${doomed}` }).click();
  await target.getByRole("button", { name: "Delete", exact: true }).click();

  await expect(page.locator(".project-browser")).not.toContainText(doomed, { timeout: 15_000 });
  await expect(page.locator(".menubar")).toContainText(keep);
});

// A7: the browser shows one card per project, marks the open one, and renders
// a real page thumbnail for a project that has artwork.
test("A7: project browser grids every project with a thumbnail", async ({
  page,
  request,
  baseURL,
}) => {
  const uniq = Date.now().toString(36);
  const empty = `Blank ${uniq}`;
  const drawn = `Drawn ${uniq}`;
  await freshProject(request, baseURL!, empty);
  await freshProject(request, baseURL!, drawn);
  await drawSomething(request, baseURL!);
  await gotoApp(page);

  await openBrowser(page);
  await expect(card(page, empty)).toHaveCount(1);
  await expect(card(page, drawn)).toHaveCount(1);

  // The open project is the marked one.
  await expect(card(page, drawn)).toHaveClass(/current/);
  await expect(card(page, empty)).not.toHaveClass(/current/);

  // The project with artwork gets a rendered page; the empty one falls back to
  // the placeholder tile rather than a broken image.
  const thumbnail = card(page, drawn).locator("img");
  await expect(thumbnail).toBeVisible();
  await expect
    .poll(async () => thumbnail.evaluate((img: HTMLImageElement) => img.naturalWidth), {
      timeout: 20_000,
      message: "thumbnail renders",
    })
    .toBeGreaterThan(0);
  await expect(card(page, empty).locator(".placeholder")).toBeVisible();
});

// A8: search narrows the grid; the sort toggle reorders it.
test("A8: project browser searches and sorts", async ({ page, request, baseURL }) => {
  const uniq = Date.now().toString(36);
  // Oldest is alphabetically first, so "Recent" and "Name" disagree — which is
  // the only way the toggle proves it does anything.
  const alfa = `Alfa ${uniq}`;
  const zulu = `Zulu ${uniq}`;
  await freshProject(request, baseURL!, alfa);
  await freshProject(request, baseURL!, zulu);
  await gotoApp(page);

  await openBrowser(page);
  const names = page.locator(".project-browser .card .name");

  await page.getByLabel("Search projects").fill(uniq);
  await expect(names).toHaveCount(2);
  await expect(names.first()).toContainText(zulu); // Recent is the default
  await expect(names.last()).toContainText(alfa);

  await page.getByRole("button", { name: "Name", exact: true }).click();
  await expect(names.first()).toContainText(alfa);
  await expect(names.last()).toContainText(zulu);

  await page.getByLabel("Search projects").fill(zulu);
  await expect(names).toHaveCount(1);
  await expect(names.first()).toContainText(zulu);

  await page.getByLabel("Search projects").fill(`no such project ${uniq}`);
  await expect(page.locator(".project-browser")).toContainText("No project matches");
});

// A6: first-run empty state — all primary actions are disabled until a layer exists.
// UX: the canvas has no visible on-screen guidance for new users (empty state should add a hint).
test("A6: empty state disables Regenerate, Plot, and Export", async ({ page, request, baseURL }) => {
  await freshProject(request, baseURL!, "Empty");
  let failFirstBootFetch = true;
  await page.route("**/api/pfm/list", async (route) => {
    if (failFirstBootFetch && route.request().method() === "GET") {
      failFirstBootFetch = false;
      await route.abort("failed");
      return;
    }
    await route.continue();
  });
  await gotoApp(page);

  await expect(page.locator('button[title="Regenerate selected layer"]')).toBeDisabled();
  await expect(page.locator('button[title="Plot"]')).toBeDisabled();

  await page.getByRole("button", { name: "File" }).click();
  await expect(page.getByRole("button", { name: "Export SVG" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Export layers (zip)" })).toBeDisabled();
});
