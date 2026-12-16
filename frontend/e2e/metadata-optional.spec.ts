import { expect, test } from "@playwright/test";
import { apiJson, ensureLocation, login } from "./support";

// The e2e backend registers no metadata provider (the mock provider is test-only and `create_app`
// never registers it), so a provider-backed candidate cannot be produced here. Candidate accept,
// decline, locks and the scan candidate commit are covered by Vitest against the contract shapes.
// What this proves end to end: with providers off, metadata stays optional and editing is unaffected.

test("providers off: Find metadata explains it is optional, search degrades, editing still works", async ({ page }) => {
  await login(page);
  await ensureLocation(page, "E2E Shelf");
  const created = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title: "E2E Metadata Optional", metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "HARDCOVER", quantity: 1 }] },
    holding: { ownership_kind: "PHYSICAL" },
  });
  await page.goto(`/works/${created.work.id}`);
  await expect(page.getByRole("heading", { name: "E2E Metadata Optional" })).toBeVisible();
  await page.getByRole("tab", { name: "Metadata & IDs" }).click();
  await expect(page).toHaveURL(/\?tab=metadata$/);
  await expect(page.getByText(/No open suggestions/)).toBeVisible();

  await page.getByRole("button", { name: "Find metadata" }).click();
  await expect(page.getByTestId("enrich-error")).toContainText(/optional/);

  await page.getByRole("button", { name: "Search by title" }).click();
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByRole("form", { name: "Search metadata providers" }).getByText(/No metadata provider is turned on/)).toBeVisible();

  // Editing is never blocked.
  await page.getByRole("button", { name: "Edit work" }).click();
  const editor = page.getByRole("dialog", { name: "Edit work" });
  await editor.getByLabel("Description").fill("Edited by hand.");
  await editor.getByRole("button", { name: "Save changes" }).click();
  await expect(editor).toBeHidden();
  await page.getByRole("tab", { name: "Overview" }).click();
  await expect(page.getByText("Edited by hand.")).toBeVisible();

  // Attribution page is reachable from the footer.
  await page.getByRole("link", { name: "About data sources" }).first().click();
  await expect(page.getByText("This product uses the TMDB API but is not endorsed or certified by TMDB.")).toBeVisible();
});
