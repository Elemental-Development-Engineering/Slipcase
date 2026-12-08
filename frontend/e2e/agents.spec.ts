import { expect, test } from "@playwright/test";
import { login } from "./support";

// M6-07 through the UI: issue a read-only token in Settings -> Agents, copy it and a snippet, use the
// token against the API (it can read, it cannot write), revoke it, and the next call fails.

test("issue, copy, use, revoke: the revoked token fails on the next request", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await login(page);
  await page.goto("/settings?tab=people");
  await page.getByRole("link", { name: "Manage agents and tokens" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Agents" })).toBeVisible();

  await page.getByRole("button", { name: "Issue a token" }).click();
  const wizard = page.getByRole("form", { name: "Issue a token" });
  await wizard.getByLabel("Agent name").fill("e2e-agent");
  await wizard.getByLabel("Sponsor").selectOption({ index: 1 });
  await wizard.getByRole("button", { name: "Next" }).click();
  await expect(wizard.getByRole("checkbox", { name: /Read the catalog/ })).toBeChecked();
  await wizard.getByRole("button", { name: "Next" }).click();
  await expect(wizard.getByText("Read only: it cannot change anything.")).toBeVisible();
  const issued = page.waitForResponse((r) => r.url().endsWith("/api/v1/agent-tokens") && r.request().method() === "POST");
  await wizard.getByRole("button", { name: "Issue token" }).click();
  expect((await issued).request().headers()["idempotency-key"]).toBeUndefined();

  const secretBox = page.getByLabel("Token (shown once)");
  await expect(secretBox).toHaveValue(/^slp_[a-z0-9]{12}_[A-Za-z0-9_-]{43}$/);
  const token = await secretBox.inputValue();

  await page.getByRole("button", { name: "Copy token" }).click();
  await expect(page.getByText("Copied.").first()).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(token);

  await page.getByRole("button", { name: "Copy Hermes (HTTP, recommended)" }).click();
  const hermes = await page.evaluate(() => navigator.clipboard.readText());
  expect(hermes).toContain('Authorization: "Bearer ${SLIPCASE_TOKEN}"');
  expect(hermes).toMatch(/url: "http[^"]+\/mcp"/);
  expect(hermes).not.toContain(token.slice(17));

  // The token works as a bearer token: it reads, and a write is refused.
  const auth = { Authorization: `Bearer ${token}` };
  const me = await page.request.get("/api/v1/auth/me", { headers: auth });
  expect(me.status()).toBe(200);
  expect((await me.json()).actor.label).toBe("agent:e2e-agent");
  expect((await page.request.get("/api/v1/search?q=anything", { headers: auth })).status()).toBe(200);
  const write = await page.request.post("/api/v1/works", { headers: auth, data: { type: "BOOK", title: "Agent write", metadata_state: "PROVISIONAL" } });
  expect(write.status()).toBe(403);
  expect((await write.json()).error.code).toBe("INSUFFICIENT_SCOPE");

  await page.getByRole("button", { name: "Done, I have stored it" }).click();
  await expect(page.getByLabel("Token (shown once)")).toHaveCount(0);

  await page.getByRole("link", { name: "Manage e2e-agent" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("e2e-agent");
  await expect(page.getByRole("list", { name: "Agent activity log" })).toContainText("Agent token agent:e2e-agent issued");
  await page.getByRole("button", { name: "Revoke" }).click();
  const dialog = page.getByRole("dialog", { name: "Revoke e2e-agent?" });
  await dialog.getByLabel(/Reason/).fill("e2e done");
  await dialog.getByRole("button", { name: "Revoke token" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Revoked");

  const after = await page.request.get("/api/v1/auth/me", { headers: auth });
  expect(after.status()).toBe(401);
  expect((await after.json()).error.details.reason).toBe("revoked");
});
