import { readFileSync } from "fs";
import { join } from "path";
import {
  ASSETS,
  expect,
  freshProject,
  gotoApp,
  test,
  waitForGeneratedLayer,
} from "./fixtures";

test("debug mode records an LLM-readable redacted user journey", async ({
  page,
  request,
  baseURL,
}) => {
  const events: Record<string, any>[] = [];
  await page.route("**/api/debug/config", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        enabled: true,
        session_id: "debug_e2e",
        file: "/tmp/debug-actions-e2e.jsonl",
      }),
    });
  });
  await page.route("**/api/debug/actions", async (route) => {
    const body = route.request().postDataJSON();
    events.push(...(body?.events ?? []));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ok: true, recorded: body?.events?.length ?? 0 }),
    });
  });

  await freshProject(request, baseURL!, "E2E debug action trace");
  await gotoApp(page);
  await page
    .locator('input[data-purpose="document-import"]')
    .setInputFiles(join(ASSETS, "sample.png"));
  await expect(page.locator(".menubar")).toContainText("sample.png");
  await page.locator(".layer").locator('button[title="Delete"]').click();
  await page.getByRole("button", { name: "＋ Generator" }).click();
  await page.getByRole("button", { name: "✦ Generate", exact: true }).click();
  await waitForGeneratedLayer(request, baseURL!);

  await expect
    .poll(
      () => {
        const kinds = new Set(events.map((event) => event.kind));
        return [
          kinds.has("ui.click"),
          kinds.has("ui.change"),
          kinds.has("api.response"),
          kinds.has("state.changed"),
          events.some(
            (event) =>
              event.kind === "state.changed" &&
              event.state?.layers?.some(
                (layer: { kind: string }) => layer.kind === "generate",
              ),
          ),
        ];
      },
      { timeout: 10_000, message: "wait for a flushed debug action batch" },
    )
    .toEqual([true, true, true, true, true]);

  const fileChange = events.find(
    (event) =>
      event.kind === "ui.change" && event.change?.kind === "file",
  );
  expect(fileChange?.change?.files?.[0]).toMatchObject({
    media_type: "image/png",
    suffix: ".png",
  });
  expect(fileChange?.change?.files?.[0]?.bytes).toBeGreaterThan(0);

  const uploadResponse = events.find(
    (event) =>
      event.kind === "api.response" &&
      event.method === "POST" &&
      event.path === "/api/image",
  );
  expect(uploadResponse).toMatchObject({ status: 200, ok: true });
  expect(uploadResponse?.request_id).toMatch(/^req_/);
  expect(
    events.some(
      (event) =>
        event.kind === "api.response" &&
        event.method === "DELETE" &&
        event.path.startsWith("/api/composition/layers/"),
    ),
  ).toBe(true);

  const generatedState = events.find(
    (event) =>
      event.kind === "state.changed" &&
      event.state?.layers?.some(
        (layer: { kind: string }) => layer.kind === "generate",
      ),
  );
  expect(generatedState).toBeTruthy();

  const serialized = JSON.stringify(events);
  expect(serialized).not.toContain("sample.png");
  expect(serialized).not.toContain("<svg");
  expect(serialized).not.toContain("data:image");
  expect(serialized).not.toContain(
    readFileSync(join(ASSETS, "sample.png")).toString("base64").slice(0, 40),
  );
});
