import { expect, test, type Page } from "@playwright/test";
import { apiJson, horizontalOverflow, login, makeJpeg, undersizedControls } from "./support";

// The AI screens in the phone sweep (see phone-targets.spec.ts for the rule): every visible control is
// at least 44x44 px below the `sm` breakpoint and no page scrolls sideways, at 360 and 320 px. They live
// in their own file because they need the AI-enabled backend ("ai-phone" project).

const WIDTHS = [360, 320];

async function sweep(page: Page, label: string): Promise<void> {
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 740 });
    expect.soft(await horizontalOverflow(page), `${label} at ${width}px: horizontal overflow`).toBeLessThanOrEqual(0);
    expect.soft(await undersizedControls(page, "body", 44), `${label} at ${width}px: controls under 44x44`).toEqual([]);
  }
  await page.setViewportSize({ width: 360, height: 740 });
}

test("AI screens: 44 px tap targets and no horizontal scroll at 360 and 320 px", async ({ page }) => {
  await login(page);
  await page.setViewportSize({ width: 360, height: 740 });

  // Add page: the entry point, the notice gate, progress/result.
  await page.goto("/add");
  await expect(page.getByTestId("ai-entry")).toBeVisible();
  await sweep(page, "Add page with AI entry");
  await page.getByRole("button", { name: /Describe it/ }).click();
  await expect(page.getByTestId("ai-notice")).toBeVisible();
  await sweep(page, "AI notice and confirmation");
  await page.getByLabel("Describe it", { exact: true }).fill("Green paperback, The Glass Orchard by Mira Example");
  await page.getByRole("checkbox", { name: /I understand/ }).check();
  await page.getByRole("button", { name: "Send to AI" }).click();
  await expect(page.getByTestId("ai-result")).toBeVisible({ timeout: 30_000 });
  await sweep(page, "AI suggestion review (new entry)");
  await page.getByRole("button", { name: "Use these in the form" }).click();
  await expect(page.getByTestId("ai-in-use")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Edition & series details/ })).toHaveAttribute("aria-expanded", "true");
  await sweep(page, "Add page prefilled from AI");

  // A photo on a Work: the per-photo button and the dialog.
  const created = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title: "E2E AI Phone", metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "PAPERBACK", quantity: 1 }] },
  });
  await page.goto(`/works/${created.work.id}?tab=photos`);
  const panel = page.getByRole("region", { name: "Photos" });
  const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
  await panel.getByTestId("photo-input-library").setInputFiles({ name: "cover.jpg", mimeType: "image/jpeg", buffer: await makeJpeg(page) });
  expect((await upload).status()).toBe(201);
  await expect(panel.getByRole("img", { name: "Cover (front) photo" })).toBeVisible({ timeout: 30_000 });
  await sweep(page, "Work photos with the AI text action");
  await panel.getByRole("button", { name: /^Open cover/ }).click();
  await sweep(page, "Photo viewer with the AI image action");
  await page.getByRole("dialog", { name: "Cover (front) photo" }).getByRole("button", { name: "Ask AI to suggest details" }).click();
  await expect(page.getByRole("dialog").getByTestId("ai-notice")).toBeVisible();
  await sweep(page, "AI dialog on a photo");
  await page.getByRole("dialog").getByRole("checkbox", { name: /I understand/ }).check();
  await page.getByRole("dialog").getByRole("button", { name: "Send to AI" }).click();
  await expect(page.getByRole("dialog").getByTestId("ai-result")).toBeVisible({ timeout: 30_000 });
  await sweep(page, "AI suggestion review (existing title)");
  await page.keyboard.press("Escape");

  await page.goto("/settings?tab=metadata");
  await expect(page.getByTestId("ai-settings")).toContainText("fake-vision");
  await sweep(page, "Settings with the AI section");
});
