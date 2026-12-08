import { expect, test } from "@playwright/test";
import { apiJson, login } from "./support";

// The default e2e backend has AI off (no AI_* variable): the app must look exactly as before M7.
test("AI off: the API says so and nothing AI-related is visible except one read-only Settings line", async ({ page }) => {
  await login(page);
  const status = await apiJson<{ enabled: boolean; usable: boolean }>(page, "GET", "/api/v1/ai/status");
  expect(status.enabled).toBe(false);

  await page.goto("/add");
  await expect(page.getByRole("heading", { name: "Add a title" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Describe it/ })).toHaveCount(0);
  await expect(page.getByText(/\bAI\b/)).toHaveCount(0);

  await page.goto("/scan");
  await expect(page.getByRole("heading", { name: "Scan" }).first()).toBeVisible();
  await expect(page.getByText(/\bAI\b/)).toHaveCount(0);

  await page.goto("/settings?tab=metadata");
  const section = page.getByTestId("ai-settings");
  await expect(section).toContainText("Off.");
  await expect(section.getByText("Model", { exact: true })).toHaveCount(0);
});
