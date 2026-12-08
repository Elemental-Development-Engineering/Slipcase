import { expect, test, type Page } from "@playwright/test";
import { apiJson, fakeAiCount, fakeAiMode, login, makeJpeg } from "./support";

// M7 end to end against the AI-enabled backend (AI_ENABLED=true, the endpoint is a fake OpenAI-compatible
// server on loopback, AI_ALLOW_PRIVATE_ENDPOINT=true). Runs in the "ai" project; the other projects use a
// backend with AI off. The fake model always "reads" the same cover (fake-ai-server.mjs).

test.afterEach(async ({ page }) => {
  await fakeAiMode(page, "ok");
});

async function sendDescription(page: Page, text: string): Promise<void> {
  await page.getByRole("button", { name: /Describe it/ }).first().click();
  const gate = page.getByRole("form", { name: "Ask AI" });
  await expect(gate.getByTestId("ai-notice")).toContainText("127.0.0.1");
  await expect(gate.getByTestId("ai-plain-http")).toBeVisible(); // loopback over plain http is warned about
  await gate.getByLabel("Describe it").fill(text);
  await gate.getByRole("checkbox", { name: /I understand/ }).check();
  await gate.getByRole("button", { name: "Send to AI" }).click();
}

test("describe it: notice, suggestion, edit one field, commit a NEEDS_VERIFICATION entry", async ({ page }) => {
  await login(page);
  await page.goto("/add");
  await expect(page.getByRole("heading", { name: "Add a title" })).toBeVisible();

  const before = await fakeAiCount(page);
  await page.getByRole("button", { name: /Describe it/ }).click();
  // The notice is on screen and nothing has been sent yet.
  await expect(page.getByTestId("ai-notice")).toBeVisible();
  await page.getByLabel("Describe it", { exact: true }).fill("Green paperback, The Glass Orchard by Mira Example");
  await expect(page.getByRole("button", { name: "Send to AI" })).toBeDisabled();
  expect(await fakeAiCount(page)).toBe(before);
  await page.getByRole("checkbox", { name: /I understand/ }).check();
  await page.getByRole("button", { name: "Send to AI" }).click();

  const result = page.getByTestId("ai-result");
  await expect(result).toBeVisible({ timeout: 30_000 });
  expect(await fakeAiCount(page)).toBe(before + 1);
  await expect(result.getByTestId("ai-source-label")).toHaveText("AI suggestion");
  await expect(result.getByTestId("ai-identifier-status")).toHaveAttribute("data-status", "UNCONFIRMED");
  await expect(result.getByTestId("ai-state-note")).toContainText("Needs verification");

  // Edit one field, then use the rest.
  const title = page.getByLabel("Title (from AI)");
  await expect(title).toHaveValue("The Glass Orchard");
  await title.fill("The Glass Orchard (E2E edit)");
  await page.getByRole("button", { name: "Use these in the form" }).click();
  await expect(page.getByTestId("ai-in-use")).toBeVisible();
  await expect(page.getByLabel("Title", { exact: true })).toHaveValue("The Glass Orchard (E2E edit)");
  await expect(page.getByRole("button", { name: /^Edition & series details/ })).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByLabel("Edition year")).toHaveValue("2009");

  await page.getByLabel(/I own a copy/).uncheck();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Added" })).toBeVisible();

  const found = await apiJson<{ items: { id: string; title: string }[] }>(page, "GET", `/api/v1/search?q=${encodeURIComponent("The Glass Orchard (E2E edit)")}`);
  const work = await apiJson<{ metadata_state: string; releases: { id: string }[] }>(page, "GET", `/api/v1/works/${found.items.find((w) => w.title === "The Glass Orchard (E2E edit)")!.id}`);
  expect(work.metadata_state).toBe("NEEDS_VERIFICATION"); // the state the review note announced; never VERIFIED from AI alone
  const release = await apiJson<{ metadata_state: string; field_provenance: Record<string, { source: string; ai: { endpoint_host: string } | null }>; identifiers: { source: string }[] }>(
    page,
    "GET",
    `/api/v1/releases/${work.releases[0]!.id}`,
  );
  expect(release.metadata_state).toBe("NEEDS_VERIFICATION");
  expect(release.field_provenance["release_year"]?.source).toBe("AI_INFERRED");
  expect(release.field_provenance["release_year"]?.ai?.endpoint_host).toBe("127.0.0.1");
  expect(release.identifiers.map((i) => i.source)).toContain("AI_INFERRED");
});

test("use a photo on /add: notice, suggestion, edit one field, commit with the photo kept", async ({ page }) => {
  await login(page);
  await page.goto("/add");
  await expect(page.getByRole("heading", { name: "Add a title" })).toBeVisible();

  const before = await fakeAiCount(page);
  await page.getByTestId("ai-photo-input").setInputFiles({ name: "cover.jpg", mimeType: "image/jpeg", buffer: await makeJpeg(page) });
  const gate = page.getByRole("form", { name: "Ask AI" });
  await expect(gate.getByTestId("ai-photo-preview")).toContainText("cover.jpg");
  await expect(gate.getByTestId("ai-notice")).toContainText("127.0.0.1");
  await expect(gate.getByRole("button", { name: "Send to AI" })).toBeDisabled();
  expect(await fakeAiCount(page)).toBe(before); // nothing sent before the notice is confirmed
  await gate.getByRole("checkbox", { name: /I understand/ }).check();
  const sent = page.waitForResponse((r) => r.url().endsWith("/api/v1/ai/analyses") && r.request().method() === "POST");
  await gate.getByRole("button", { name: "Send to AI" }).click();
  const accepted = await sent;
  expect(accepted.status()).toBe(202);
  expect(JSON.stringify(await accepted.json())).not.toMatch(/ai-staging|\.webp|\/data\//); // no staged path in the view

  const result = page.getByTestId("ai-result");
  await expect(result).toBeVisible({ timeout: 30_000 });
  expect(await fakeAiCount(page)).toBe(before + 1);
  await expect(page.getByTestId("ai-keep-photo").getByRole("checkbox")).not.toBeChecked(); // opt-in
  await page.getByTestId("ai-keep-photo").getByRole("checkbox").check();
  await page.getByLabel("Title (from AI)").fill("The Glass Orchard (E2E photo)");
  // The fake model always reads the same ISBN; skip it so this is a new edition whatever ran first.
  await page.getByRole("checkbox", { name: "Use identifiers from AI" }).uncheck();
  await page.getByRole("button", { name: "Use these in the form" }).click();
  await expect(page.getByLabel("Title", { exact: true })).toHaveValue("The Glass Orchard (E2E photo)");
  await expect(page.getByTestId("ai-keep-photo-form").getByRole("checkbox")).toBeChecked();

  await page.getByLabel(/I own a copy/).uncheck();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Added" })).toBeVisible();
  await expect(page.getByTestId("photo-kept")).toBeVisible();

  const found = await apiJson<{ items: { id: string; title: string }[] }>(page, "GET", `/api/v1/search?q=${encodeURIComponent("The Glass Orchard (E2E photo)")}`);
  const work = await apiJson<{ metadata_state: string; releases: { id: string }[] }>(page, "GET", `/api/v1/works/${found.items.find((w) => w.title === "The Glass Orchard (E2E photo)")!.id}`);
  expect(work.metadata_state).not.toBe("VERIFIED");
  const release = await apiJson<{ metadata_state: string; images: { cover_id: string | null; items: { id: string; source: string; role: string }[] } }>(
    page,
    "GET",
    `/api/v1/releases/${work.releases[0]!.id}`,
  );
  expect(release.metadata_state).not.toBe("VERIFIED");
  expect(release.images.items).toHaveLength(1);
  expect(release.images.items[0]).toMatchObject({ source: "USER_UPLOAD", role: "COVER" });
  expect(release.images.cover_id).toBe(release.images.items[0]!.id);

  await page.getByRole("link", { name: "Open the edition" }).click();
  await page.getByRole("tab", { name: /^Photos/ }).click();
  await expect(page.getByRole("region", { name: "Photos" }).getByRole("img", { name: "Cover (front) photo" })).toBeVisible({ timeout: 30_000 });
});

test("a photo of an existing title: ask AI, accept with an explicit overwrite", async ({ page }) => {
  await login(page);
  const created = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title: "E2E Untitled Photo", metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "PAPERBACK", quantity: 1 }] },
  });
  await page.goto(`/works/${created.work.id}?tab=photos`);
  const panel = page.getByRole("region", { name: "Photos" });
  const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
  await panel.getByTestId("photo-input-library").setInputFiles({ name: "cover.jpg", mimeType: "image/jpeg", buffer: await makeJpeg(page) });
  expect((await upload).status()).toBe(201);
  await expect(panel.getByRole("img", { name: "Cover (front) photo" })).toBeVisible({ timeout: 30_000 });

  const before = await fakeAiCount(page);
  await panel.getByRole("button", { name: /^Open cover/ }).click();
  await page.getByRole("dialog", { name: "Cover (front) photo" }).getByRole("button", { name: "Ask AI to suggest details" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByTestId("ai-notice")).toContainText("photo");
  expect(await fakeAiCount(page)).toBe(before);
  await dialog.getByRole("checkbox", { name: /I understand/ }).check();
  await dialog.getByRole("button", { name: "Send to AI" }).click();
  await expect(dialog.getByTestId("ai-result")).toBeVisible({ timeout: 30_000 });
  expect(await fakeAiCount(page)).toBe(before + 1);

  // The title was entered by a person, so replacing it is an explicit, warned choice.
  await expect(dialog.getByTestId("locked")).toContainText("kept unless you overwrite it");
  await dialog.getByRole("checkbox", { name: /Overwrite my confirmed title/ }).check();
  await dialog.getByRole("button", { name: /^Accept \d+ field/ }).click();
  await expect(dialog.getByTestId("ai-decided")).toContainText("Applied");
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "The Glass Orchard" })).toBeVisible();
});

test("the model fails (HTTP 500): a clear message, and the entry is finished by hand", async ({ page }) => {
  await login(page);
  await fakeAiMode(page, "fail");
  await page.goto("/add");
  await page.getByLabel("Title", { exact: true }).fill("E2E Typed Despite AI");
  await sendDescription(page, "anything");

  const failed = page.getByTestId("ai-failed");
  await expect(failed).toBeVisible({ timeout: 30_000 });
  await expect(failed).toContainText("The AI model server answered with an error.");
  await failed.getByRole("button", { name: "Continue manually" }).click();
  await expect(page.getByTestId("ai-failed")).toHaveCount(0);
  await expect(page.getByLabel("Title", { exact: true })).toHaveValue("E2E Typed Despite AI");

  await page.getByLabel(/I own a copy/).uncheck();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Added" })).toBeVisible();
  const found = await apiJson<{ items: { title: string }[] }>(page, "GET", `/api/v1/search?q=${encodeURIComponent("E2E Typed Despite AI")}`);
  expect(found.items.map((w) => w.title)).toContain("E2E Typed Despite AI");
});

test("Settings shows the AI configuration read-only and never the key", async ({ page }) => {
  await login(page);
  await page.goto("/settings?tab=metadata");
  const section = page.getByTestId("ai-settings");
  await expect(section).toContainText("fake-vision");
  await expect(section).toContainText("127.0.0.1");
  await expect(section).toContainText(/plain HTTP/i);
  await expect(section).toContainText(/Key set\s*Yes/);
  await expect(page.getByText("e2e-dummy-key")).toHaveCount(0);
});
