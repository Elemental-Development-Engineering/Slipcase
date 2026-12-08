import { expect, test } from "@playwright/test";
import { holdingsOfTitle, isbn13, login } from "./support";

test("a commit whose response is lost is retried with the same key and saves exactly one copy", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: "Scan", exact: true }).click();
  await page.getByRole("button", { name: "Enter code" }).click();
  await page.getByRole("textbox", { name: "Enter code" }).fill(isbn13("555000111"));
  await page.getByRole("button", { name: "Look up" }).click();
  await page.getByRole("button", { name: "Create manually" }).click();
  const form = page.getByRole("form", { name: "Confirm add" });
  await form.getByLabel("Title").fill("E2E Retry Title");

  // First attempt: let the server process it, then drop the response (phone loses signal).
  const keys: (string | undefined)[] = [];
  let attempts = 0;
  await page.route("**/api/v1/intake/commit", async (route) => {
    attempts += 1;
    keys.push(await route.request().headerValue("idempotency-key") ?? undefined);
    if (attempts === 1) {
      await route.fetch();
      await route.abort("connectionreset");
    } else {
      await route.continue();
    }
  });

  await form.getByRole("button", { name: "Add this copy" }).click();
  await expect(page.getByText(/Could not reach the server/)).toBeVisible();
  expect(await holdingsOfTitle(page, "E2E Retry Title")).toBe(1); // it did save on the server
  await expect(page.getByTestId("added-count")).toHaveText("0"); // but the phone never heard back

  // Closing with a missing response retains the original commit across a reload.
  await page.getByRole("dialog", { name: "Scan result" }).getByRole("button", { name: "Close" }).click();
  await page.reload();
  await page.getByRole("button", { name: "Recent 1" }).click();
  const recent = page.getByRole("dialog", { name: "Recent scans" });
  await recent.getByRole("button", { name: "Retry" }).click();
  await expect(recent.getByRole("link", { name: "Open", exact: true })).toBeVisible();
  await recent.getByRole("button", { name: "Close" }).click();
  await expect(page.getByTestId("added-count")).toHaveText("1");
  expect(attempts).toBe(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  expect(await holdingsOfTitle(page, "E2E Retry Title")).toBe(1); // still exactly one
});
