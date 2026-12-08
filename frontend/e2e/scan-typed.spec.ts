import { expect, test, type Page } from "@playwright/test";
import { ensureLocation, holdingsOfTitle, horizontalOverflow, isbn13, login, undersizedControls } from "./support";

const SHELF = "E2E Shelf";

async function lookUp(page: Page, code: string): Promise<void> {
  const open = page.getByRole("button", { name: "Enter code", expanded: false });
  if (await open.isVisible()) await open.click();
  const box = page.getByRole("textbox", { name: "Enter code" });
  await box.fill(code);
  await page.getByRole("button", { name: "Look up" }).click();
}

/** The camera is really running: Pause is enabled and the preview holds a live video track. */
async function expectCameraLive(page: Page): Promise<void> {
  await expect(page.getByRole("button", { name: "Pause" })).toBeEnabled();
  await expect
    .poll(() =>
      page.getByLabel("Camera preview").evaluate((el) => {
        const stream = (el as HTMLVideoElement).srcObject as MediaStream | null;
        return stream?.getVideoTracks().some((t) => t.readyState === "live") ?? false;
      }),
    )
    .toBe(true);
}

async function createManually(page: Page, title: string, first: boolean): Promise<void> {
  await page.getByRole("button", { name: "Create manually" }).click();
  const form = page.getByRole("form", { name: "Confirm add" });
  await form.getByLabel("Title").fill(title);
  if (first) {
    await form.getByRole("button", { name: "Add format" }).click();
    await form.getByLabel("Location").selectOption({ label: SHELF });
  } else {
    // Defaults come from the last confirmed add of this session.
    await expect(form.getByLabel("Location")).toHaveText(new RegExp(SHELF));
    await expect(form.getByLabel("Format 1", { exact: true })).toBeVisible();
  }
  await form.getByRole("button", { name: "Add this copy" }).click();
}

test("typed scan of several items in a row without a page reload", async ({ page }) => {
  await login(page);
  await ensureLocation(page, SHELF);
  // A fresh load, so the reference data (locations) includes the shelf created above.
  await page.goto("/scan");
  await expect(page.getByRole("heading", { name: "Scan" })).toBeVisible();
  // The live scanner really started on the fake camera and must survive every item below.
  const video = page.getByLabel("Camera preview");
  await expect(video).toBeVisible();
  await expectCameraLive(page);
  await expect(page.getByRole("button", { name: "Photo", exact: true })).toBeVisible();
  await page.evaluate(() => ((window as unknown as { __noReload: boolean }).__noReload = true));
  const count = page.getByTestId("added-count");
  await expect(count).toHaveText("0");

  const a = isbn13("123456789");
  const b = isbn13("223456789");
  const c = isbn13("323456789");
  const d = isbn13("423456789");
  const badDigit = `${b.slice(0, 12)}${(Number(b[12]) + 1) % 10}`;

  // 1. New item: no match, create manually, scanned code attached.
  await lookUp(page, a);
  const result = page.getByRole("dialog", { name: "Scan result" });
  await expect(result.getByTestId("state-none")).toBeVisible();
  await createManually(page, "E2E Alpha", true);
  await expect(result).toBeHidden();
  await expect(count).toHaveText("1");
  await expect(page.getByTestId("toast")).toContainText("E2E Alpha");

  // 2. The same code again: Already owned, add another copy.
  await lookUp(page, a);
  const owned = page.getByTestId("state-owned");
  await expect(owned).toContainText("Already owned");
  await expect(owned).toContainText("1 owned");
  await owned.getByRole("button", { name: "Add another copy" }).click();
  await page.getByRole("form", { name: "Confirm add" }).getByRole("button", { name: "Add this copy" }).click();
  await expect(count).toHaveText("2");
  expect(await holdingsOfTitle(page, "E2E Alpha")).toBe(2);

  // 3. A different unknown code.
  await lookUp(page, b);
  await expect(page.getByTestId("state-none")).toBeVisible();
  await createManually(page, "E2E Bravo", false);
  await expect(count).toHaveText("3");

  // 4. Wrong check digit: message with the expected digit, nothing is saved, count unchanged.
  await lookUp(page, badDigit);
  await expect(page.getByTestId("state-invalid")).toContainText("check digit");
  await expect(page.getByTestId("expected-check-digit")).toHaveText(b[12]!);
  await expect(page.getByRole("button", { name: "Keep as unverified code" })).toBeVisible();
  await page.getByRole("button", { name: "Rescan" }).click();
  await expect(count).toHaveText("3");

  // 5 and 6. Two more new items.
  await lookUp(page, c);
  await createManually(page, "E2E Charlie", false);
  await expect(count).toHaveText("4");
  await lookUp(page, d);
  await createManually(page, "E2E Delta", false);
  await expect(count).toHaveText("5");

  const recent = page.getByRole("dialog", { name: "Recent scans" });
  await page.getByRole("button", { name: "Recent 5" }).click();
  await expect(recent.getByTestId("recent-list").getByRole("listitem")).toHaveCount(5);
  await recent.getByRole("button", { name: "Close" }).click();
  await expect(video).toBeVisible();
  await expectCameraLive(page);
  expect(await page.evaluate(() => (window as unknown as { __noReload?: boolean }).__noReload)).toBe(true);
  expect(await holdingsOfTitle(page, "E2E Bravo")).toBe(1);

  // The list and the count survive leaving the Scan screen and coming back (same tab).
  await page.getByRole("link", { name: /Library/ }).click();
  await page.getByRole("link", { name: "Scan", exact: true }).click();
  await expect(page.getByTestId("added-count")).toHaveText("5");
  await page.getByRole("button", { name: "Recent 5" }).click();
  await expect(page.getByTestId("recent-list").getByRole("listitem")).toHaveCount(5);
});

test("live scanner controls and sheets fit a small viewport without scrolling the page", async ({ page }) => {
  await login(page);
  for (const width of [360, 320]) {
    await page.setViewportSize({ width, height: 568 });
    await page.goto("/scan");
    await expectCameraLive(page);
    await expect(page.getByTestId("viewfinder")).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("button", { name: "Take or upload barcode photo" })).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("button", { name: /^Recent/ })).toBeInViewport({ ratio: 1 });
    expect(await undersizedControls(page, "body")).toEqual([]);
    expect(await horizontalOverflow(page)).toBe(0);
    await lookUp(page, isbn13("988123456"));
    const result = page.getByRole("dialog", { name: "Scan result" });
    await result.getByRole("button", { name: "Create manually" }).click();
    await expect(result.getByRole("button", { name: "Add this copy" })).toBeInViewport({ ratio: 1 });
    expect(await horizontalOverflow(page)).toBe(0);
    await result.getByRole("button", { name: "Skip" }).click();
    await expect(result).toBeHidden();
    await expectCameraLive(page);
    expect(await page.evaluate(() => ({
      y: window.scrollY,
      overflow: document.documentElement.scrollHeight - window.innerHeight,
    }))).toEqual({ y: 0, overflow: 0 });
  }
});
