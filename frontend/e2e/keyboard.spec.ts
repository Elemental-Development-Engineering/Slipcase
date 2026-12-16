import { randomUUID } from "node:crypto";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { apiJson, asAgent, ensureLocation, issueAgentToken, isbn13, login, makeJpeg } from "./support";

// M8-07: keyboard-only use, in Chromium, Firefox and WebKit (Safari's engine). Every interaction below
// is a key press: no click, no pointer. Tests that need a focused starting element use `focus()`, which
// is what a Tab stop is, and then drive the page with real key events.

interface Fixture {
  work: string;
  agent: string;
  proposal: string;
}
let fx: Fixture;

test.beforeAll(async ({ browser, baseURL }) => {
  const context = await browser.newContext({ baseURL: baseURL! });
  const page = await context.newPage();
  try {
    await login(page);
    await ensureLocation(page, "E2E Shelf");
    const tag = randomUUID().slice(0, 6);
    const work = await apiJson<{ id: string }>(page, "POST", "/api/v1/works", { type: "BOOK", title: `Keys Book ${tag}`, metadata_state: "PROVISIONAL" });
    await page.goto(`/works/${work.id}?tab=photos`);
    const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
    await page.getByRole("region", { name: "Photos" }).getByTestId("photo-input-library").setInputFiles({ name: "k.jpg", mimeType: "image/jpeg", buffer: await makeJpeg(page) });
    expect((await upload).status()).toBe(201);
    const token = await issueAgentToken(page, `keys-${tag}`, ["catalog:read", "proposals:write"]);
    const target = await apiJson<{ id: string; revision: number }>(page, "POST", "/api/v1/works", { type: "BOOK", title: `Keys Review ${tag}`, metadata_state: "PROVISIONAL" });
    const proposal = await asAgent<{ id: string }>(
      page,
      token,
      "POST",
      "/api/v1/proposals",
      {
        rationale: "Keyboard check.",
        evidence: { identifiers: [{ scheme: "ISBN_13", value: "9780000000002" }], notes: "n" },
        operations: [{ command: "UpdateWork", target_entity_type: "work", target_id: target.id, expected_revision: target.revision, payload: { title: `Keys Review ${tag} (agent)` } }],
      },
      201,
    );
    const agents = await apiJson<{ items: { id: string; name: string }[] }>(page, "GET", "/api/v1/agent-tokens");
    fx = { work: work.id, agent: agents.items.find((a) => a.name === `keys-${tag}`)!.id, proposal: proposal.id };
  } finally {
    await context.close();
  }
});

/**
 * Safari (and Playwright's WebKit on macOS) skips links and buttons on a plain Tab unless the user turned on
 * "Press Tab to highlight each item"; Option+Tab always visits them. So WebKit on macOS gets Option+Tab, which is
 * the Safari-native way, and every other engine a plain Tab.
 */
async function tab(page: Page, backwards = false): Promise<void> {
  const safari = page.context().browser()?.browserType().name() === "webkit" && process.platform === "darwin";
  await page.keyboard.press(`${safari ? "Alt+" : ""}${backwards ? "Shift+" : ""}Tab`);
}

/** Computed focus indicator of the focused element: an outline of at least 2 px, or a box-shadow ring. */
async function expectFocusRing(page: Page, what: string): Promise<void> {
  const ring = await page.evaluate(() => {
    const el = document.activeElement as HTMLElement;
    const s = getComputedStyle(el);
    return { style: s.outlineStyle, width: parseFloat(s.outlineWidth), shadow: s.boxShadow, tag: el.tagName };
  });
  const visible = (ring.style !== "none" && ring.width >= 2) || ring.shadow !== "none";
  expect(visible, `${what}: no visible focus ring (${JSON.stringify(ring)})`).toBe(true);
}

/** Presses Tab until `target` has focus (at most `max` times); a keyboard trap or a missing stop fails. */
async function tabTo(page: Page, target: Locator, max = 40): Promise<void> {
  for (let i = 0; i < max; i++) {
    if (await target.evaluate((el) => el === document.activeElement)) return;
    await tab(page);
  }
  throw new Error(`Tab did not reach the target within ${max} presses`);
}

test("skip link: first Tab stop, visible, and Enter moves focus into the page content", async ({ page }) => {
  await login(page);
  await page.goto("/library");
  await expect(page.getByRole("heading", { level: 1, name: "Library" })).toBeAttached();
  await tab(page);
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeFocused();
  await expect(skip).toBeVisible();
  await expectFocusRing(page, "skip link");
  await page.keyboard.press("Enter");
  await expect(page.locator("main")).toBeFocused();
  // The next Tab lands inside the content, not back in the header.
  await tab(page);
  expect(await page.evaluate(() => !!document.activeElement?.closest("main"))).toBe(true);
});

test("main navigation: Tab walks every item in order with a visible focus ring, Enter follows a link", async ({ page }) => {
  await login(page);
  await page.goto("/library");
  await expect(page.getByRole("heading", { level: 1, name: "Library" })).toBeAttached();
  const nav = page.getByRole("navigation", { name: "Main" });
  const order: [string, Locator][] = [
    ["skip link", page.getByRole("link", { name: "Skip to content" })],
    ["brand", page.getByRole("link", { name: "Slipcase" })],
    ["collapse", page.getByRole("button", { name: "Collapse sidebar" })],
    ["Home", nav.getByRole("link", { name: "Home" })],
    ["Library", nav.getByRole("link", { name: "Library" })],
    ["Activity", nav.getByRole("link", { name: "Activity" })],
    ["Add", nav.getByRole("link", { name: "Add" })],
    ["Scan", nav.getByRole("link", { name: "Scan" })],
    ["Review", nav.getByRole("link", { name: /^Review/ })],
    ["Places", nav.getByRole("link", { name: "Places" })],
    ["Settings", nav.getByRole("link", { name: "Settings" })],
    ["Account", nav.getByRole("link", { name: "Account" })],
    ["Display", page.getByRole("button", { name: "Display preferences" })],
    ["About data sources", page.getByRole("link", { name: "About data sources" })],
    ["Sign out", page.getByRole("button", { name: /^Sign out/ })],
  ];
  for (const [label, locator] of order) {
    await tab(page);
    await expect(locator, `Tab should have reached ${label}`).toBeFocused();
    await expectFocusRing(page, label);
  }
  // Shift+Tab goes back; Enter on a link navigates.
  await tab(page, true);
  await expect(order.at(-2)![1]).toBeFocused();
  await nav.getByRole("link", { name: "Activity" }).focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/activity/);
});

test("More sheet: Enter opens it, Tab reaches its links, Escape closes it and returns focus to the button", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await login(page);
  await page.goto("/library");
  const more = page.getByRole("button", { name: /^More/ });
  await more.focus();
  await page.keyboard.press("Enter");
  await expect(more).toHaveAttribute("aria-expanded", "true");
  const sheet = page.getByRole("dialog", { name: "More" });
  await expect(sheet.getByRole("button", { name: "Close" })).toBeFocused();
  await tab(page);
  await expect(sheet.getByRole("link", { name: /^Review/ })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(more).toHaveAttribute("aria-expanded", "false");
  await expect(more).toBeFocused();
});

test("add form: fill and save a title with the keyboard alone", async ({ page }) => {
  await login(page);
  await page.goto("/add");
  await expect(page.getByRole("heading", { level: 1, name: "Add a title" })).toBeVisible();
  const title = `Keys Added ${randomUUID().slice(0, 6)}`;
  // Tab from the top of the page into the form: the first form field comes after the nav stops.
  const type = page.getByLabel("Type", { exact: true });
  await tabTo(page, type);
  await expectFocusRing(page, "Type select");
  await tab(page);
  await expect(page.getByLabel("Title", { exact: true })).toBeFocused();
  await expectFocusRing(page, "Title field");
  await page.keyboard.type(title);
  const save = page.getByRole("button", { name: "Save" });
  await tabTo(page, save, 60);
  await expectFocusRing(page, "Save button");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Added" })).toBeVisible();
});

test("add form: submitting it empty by keyboard moves the user to the problem", async ({ page }) => {
  await login(page);
  await page.goto("/add");
  await tabTo(page, page.getByRole("button", { name: "Save" }), 60);
  await page.keyboard.press("Enter");
  const title = page.getByLabel("Title", { exact: true });
  await expect(title).toHaveAttribute("aria-invalid", "true");
  await expect(title).toBeFocused();
});

/** Opens the dialog `name` from `trigger` with the keyboard, checks Tab stays inside it, closes it with Escape. */
async function dialogRoundTrip(page: Page, trigger: Locator, opts: { key?: "Enter" | "Space" } = {}): Promise<void> {
  await trigger.focus();
  await page.keyboard.press(opts.key === "Space" ? "Space" : "Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  // Focus moved into the dialog, and Tab (both directions) never leaves it.
  expect(await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]'))).toBe(true);
  for (let i = 0; i < 6; i++) {
    await tab(page);
    expect(await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]')), `Tab ${i + 1} left the dialog`).toBe(true);
  }
  await tab(page, true);
  expect(await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]'))).toBe(true);
  await expectFocusRing(page, "control inside the dialog");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(trigger, "focus did not return to the control that opened the dialog").toBeFocused();
}

test("detail tabs and sheets support keyboard activation, Escape and focus return", async ({ page }) => {
  await login(page);
  await page.goto(`/works/${fx.work}`);
  await dialogRoundTrip(page, page.getByRole("button", { name: "Edit work" }));
  const overview = page.getByRole("tab", { name: "Overview" });
  await overview.focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: /^Editions/ })).toBeFocused();
  await expect(page).toHaveURL(/\?tab=editions$/);
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "Photos 1" })).toBeFocused();
  await expect(page).toHaveURL(/\?tab=photos$/);
  const panel = page.getByRole("region", { name: "Photos" });
  await expect(panel.getByTestId("photo")).toHaveCount(1);
  await dialogRoundTrip(page, panel.getByRole("button", { name: "Add photo" }));
  const photo = panel.getByRole("button", { name: /^Open / }).first();
  await dialogRoundTrip(page, photo, { key: "Space" });

  await photo.focus();
  await page.keyboard.press("Enter");
  const viewer = page.getByRole("dialog", { name: "Cover (front) photo" });
  await viewer.getByRole("button", { name: "Delete photo" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog", { name: "Delete this photo?" }).getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(viewer).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(photo).toBeFocused();
  await page.goBack();
  await expect(page.getByRole("tab", { name: /^Editions/ })).toHaveAttribute("aria-selected", "true");
});

test("scan sheets trap keyboard focus and Escape returns to the scanner", async ({ page }) => {
  await login(page);
  await page.goto("/scan");
  const input = page.getByRole("textbox", { name: "Enter code" });
  const opener = page.getByRole("button", { name: "Enter code", expanded: false });
  await expect(input.or(opener).first()).toBeVisible();
  await expect(page.getByText("Starting camera…")).toBeHidden();
  if (await opener.isVisible()) {
    await tabTo(page, opener);
    await page.keyboard.press("Enter");
  }
  await tabTo(page, input);
  await page.keyboard.type(isbn13("945678900"));
  await page.keyboard.press("Enter");
  const result = page.getByRole("dialog", { name: "Scan result" });
  await expect(result.getByRole("button", { name: "Close" })).toBeFocused();
  await tabTo(page, result.getByRole("button", { name: "Skip" }));
  await page.keyboard.press("Enter");
  await expect(result).toBeHidden();
  await dialogRoundTrip(page, page.getByRole("button", { name: /^Recent (?:1|\(1\))$/ }));
});

test("review reject dialog: Escape closes, focus returns to Reject", async ({ page }) => {
  await login(page);
  await page.goto(`/review/${fx.proposal}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await dialogRoundTrip(page, page.getByRole("button", { name: "Reject" }).first());
});

test("agent revoke dialog: Escape closes, focus returns to Revoke", async ({ page }) => {
  await login(page);
  await page.goto(`/settings/agents/${fx.agent}`);
  await expect(page.getByRole("form", { name: "Edit agent" })).toBeVisible();
  await dialogRoundTrip(page, page.getByRole("button", { name: "Revoke" }));
});

test("sign in with the keyboard alone, and the error is reachable", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Username").focus();
  await page.keyboard.type("nobody");
  await tab(page);
  await page.keyboard.type("not-the-password");
  await page.keyboard.press("Enter"); // submits the form from the password field
  await expect(page.getByRole("alert").first()).toBeVisible();
});
