import { expect, test } from "@playwright/test";
import { holdingsOfTitle, isbn13, login } from "./support";

// Spec scenario 17 (plain-HTTP degraded mode), the typed-code half: over plain HTTP on a LAN host
// name the live scanner is clearly unavailable with guidance, and a typed code still adds an item.
// The photo-capture half is scan-photo.spec.ts in the same project; real phones are V-02.

test("plain HTTP: the live scanner is unavailable with guidance and a typed code adds an item", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: "Scan", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Scan" })).toBeVisible();

  expect(await page.evaluate(() => window.isSecureContext)).toBe(false);
  await expect(page.getByText(/needs a secure \(HTTPS\) connection/)).toBeVisible();
  await expect(page.getByTestId("viewfinder")).toHaveCount(0);
  await expect(page.getByLabel("Camera preview")).toHaveCount(0);

  const code = isbn13("517171717");
  const open = page.getByRole("button", { name: "Enter code" });
  if (await open.isVisible()) await open.click();
  await page.getByRole("textbox", { name: "Enter code" }).fill(code);
  await page.getByRole("button", { name: "Look up" }).click();
  await expect(page.getByTestId("scanned-code")).toHaveText(code);
  await expect(page.getByTestId("state-none")).toBeVisible();

  await page.getByRole("button", { name: "Create manually" }).click();
  const form = page.getByRole("form", { name: "Confirm add" });
  await form.getByLabel("Title").fill("Scenario 17 Typed Title");
  await form.getByRole("button", { name: "Add this copy" }).click();
  await expect(page.getByTestId("added-count")).toHaveText("1");
  expect(await holdingsOfTitle(page, "Scenario 17 Typed Title")).toBe(1);
});
