import { expect, test, type Page } from "@playwright/test";
import { apiJson, login } from "./support";

// M8-02 through the real UI and backend: an admin presses "Back up now" in Settings and sees the
// archive; a non-admin account never sees the button, and the backup and export routes refuse it.

const EVE_USER = "e2eeve";
const EVE_PASSWORD = "e2e eve household passphrase";

async function status(page: Page, url: string): Promise<number> {
  return page.evaluate(async (u) => (await fetch(u)).status, url);
}

test("an admin backs up from Settings; a non-admin sees no button and gets 403", async ({ page }) => {
  await login(page);
  await page.goto("/settings");
  await page.getByRole("tab", { name: "Backups" }).click();
  await expect(page).toHaveURL(/tab=backups/);
  const section = page.getByRole("tabpanel", { name: "Backups" }).getByTestId("backup-settings");
  await expect(section.getByRole("heading", { name: "Backups" })).toBeVisible();
  await expect(section.getByText("Off (no scheduled backups)")).toBeVisible(); // BACKUP_SCHEDULE=off in e2e
  await section.getByRole("button", { name: "Back up now" }).click();
  await expect(section.getByText(/Backup started|A backup is already running/)).toBeVisible();
  const last = section.getByTestId("backup-last-backup");
  await expect(last).toContainText(/slipcase-backup-\d{8}T\d{6}Z-[0-9a-f]{8}\.zip/, { timeout: 30_000 });
  await expect(section.getByRole("button", { name: "Back up now" })).toBeEnabled();
  expect(await status(page, "/api/v1/export?format=json")).toBe(200);

  // A non-admin account (created through the API: a password body takes no Idempotency-Key).
  const users = await apiJson<{ items: { username: string }[] }>(page, "GET", "/api/v1/users?limit=200");
  if (!users.items.some((u) => u.username === EVE_USER)) {
    await apiJson(page, "POST", "/api/v1/users", { username: EVE_USER, display_name: "E2E Eve", password: EVE_PASSWORD, role: "editor" }, { idempotent: false });
  }
  await page.getByRole("button", { name: /^Sign out/ }).click();
  await page.getByLabel("Username").fill(EVE_USER);
  await page.getByLabel("Password").fill(EVE_PASSWORD);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await expect(page.getByRole("link", { name: "Scan", exact: true })).toBeVisible();
  await page.goto("/settings");
  await expect(page.getByRole("searchbox")).toBeVisible(); // Settings is admin-only: back to the library
  await expect(page.getByRole("button", { name: "Back up now" })).toHaveCount(0);
  expect(await status(page, "/api/v1/admin/backups")).toBe(403);
  expect(await status(page, "/api/v1/export")).toBe(403);
});
