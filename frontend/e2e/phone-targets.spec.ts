import { expect, test, type Page } from "@playwright/test";
import { apiJson, ensureLocation, horizontalOverflow, isbn13, login, makeJpeg, undersizedControls } from "./support";

// The spec's phone rule: on every screen this file visits, every visible interactive element is at
// least 44x44 px below the `sm` breakpoint (each line box of a wrapped link counts), and no page
// scrolls sideways. It is a sweep of the screens listed below, not a proof about the whole app: a
// screen that is not visited is not checked (an error state, say), so a new link in one needs
// `tapLink` by convention and a visit here if it can be reached cheaply. Runs as an admin so every
// screen shows its editing controls. Checkboxes and radios are measured by their wrapping <label>.

/**
 * Allowlist of inline links inside running prose (WCAG 2.5.8 exempts them; making a word 44 px tall
 * would break the sentence). Each entry is a selector for one such link, with why. Empty on purpose:
 * calls to action and links on their own line use `tapLink`; add an entry only for a true in-sentence link.
 */
const INLINE_PROSE_LINKS: string[] = [
  // (none needed so far: every link in the app is chrome, a list row or a block-level link)
];
const ALLOW = INLINE_PROSE_LINKS.join(", ");

const WIDTHS = [360, 320];

async function sweep(page: Page, label: string): Promise<void> {
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 740 });
    expect.soft(await horizontalOverflow(page), `${label} at ${width}px: horizontal overflow`).toBeLessThanOrEqual(0);
    expect.soft(await undersizedControls(page, "body", 44, ALLOW), `${label} at ${width}px: controls under 44x44`).toEqual([]);
  }
}

async function visit(page: Page, path: string, ready: () => Promise<unknown>): Promise<void> {
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto(path);
  await ready();
}

test("display preferences fit phones and follow the system scheme until overridden", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await login(page);
  const root = page.locator("html");
  const body = page.locator("body");
  await expect(root).toHaveAttribute("data-theme", "dark");
  await expect(body).toHaveCSS("background-color", "rgb(11, 17, 21)");

  await page.emulateMedia({ colorScheme: "light" });
  await expect(root).toHaveAttribute("data-theme", "light");
  await expect(body).toHaveCSS("background-color", "rgb(248, 245, 236)");
  const opener = page.getByRole("button", { name: "Display preferences" });
  await opener.click();
  const sheet = page.getByRole("dialog", { name: "Display preferences" });
  await expect(sheet.getByRole("button", { name: "System" })).toBeFocused();
  await sweep(page, "Display preferences");
  const mobile = (await sheet.boundingBox())!;
  expect(mobile.x).toBe(0);
  expect(mobile.width).toBe(320);
  expect(mobile.y + mobile.height).toBe(740);
  expect(mobile.height).toBeLessThanOrEqual(740 * 0.85);

  await sheet.getByRole("button", { name: "AMOLED" }).click();
  await sheet.getByRole("button", { name: "Plum" }).click();
  await expect(body).toHaveCSS("background-color", "rgb(0, 0, 0)");
  await expect(root).toHaveAttribute("data-accent", "plum");
  await page.setViewportSize({ width: 1024, height: 740 });
  const desktop = (await sheet.boundingBox())!;
  expect(desktop.height).toBe(740);
  expect(desktop.x + desktop.width).toBe(1024);
  expect(desktop.width).toBeLessThan(1024);

  await page.keyboard.press("Escape");
  await expect(sheet).toBeHidden();
  await expect(opener).toBeFocused();
  await page.reload();
  await expect(root).toHaveAttribute("data-theme", "amoled");
  await expect(root).toHaveAttribute("data-accent", "plum");
});

test("every main screen: 44 px tap targets and no horizontal scroll at 360 and 320 px", async ({ page }) => {
  await login(page);
  await ensureLocation(page, "E2E Shelf");
  const locations = await apiJson<{ items: { id: string; name: string }[] }>(page, "GET", "/api/v1/locations?limit=200");
  const shelf = locations.items.find((l) => l.name === "E2E Shelf")!;
  const created = await apiJson<{ work: { id: string }; release: { id: string }; holding: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title: "E2E Phone Sweep", metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "HARDCOVER", quantity: 1 }] },
    holding: { ownership_kind: "PHYSICAL", location_id: shelf.id }, // so the Holding page shows its location link
  });

  // Two photos, so the photo panel shows its reorder controls.
  await page.goto(`/works/${created.work.id}?tab=photos`);
  const panel = page.getByRole("region", { name: "Photos" });
  for (const n of [1, 2]) {
    const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
    await panel.getByTestId("photo-input-library").setInputFiles({ name: `s${n}.jpg`, mimeType: "image/jpeg", buffer: await makeJpeg(page) });
    expect((await upload).status()).toBe(201);
    await expect(panel.getByTestId("photo")).toHaveCount(n);
  }

  await visit(page, `/library?q=E2E+Phone+Sweep&location_id=${shelf.id}&view=cozy`, () => expect(page.getByRole("link", { name: /E2E Phone Sweep/ }).first()).toBeVisible());
  await expect(page.getByRole("button", { name: "Remove Location: E2E Shelf filter" })).toBeVisible();
  await sweep(page, "Library, cozy view with filters");
  const filters = page.getByRole("button", { name: /^Filters/ });
  await filters.click();
  const sheet = page.getByRole("dialog", { name: "Filter and sort" });
  await expect(sheet.getByLabel("Location")).toHaveValue(shelf.id);
  await expect(sheet.getByRole("button", { name: "Show 1 work" })).toBeInViewport();
  await sweep(page, "Library, filters open");
  const panelBounds = (await sheet.boundingBox())!;
  expect(panelBounds.width).toBe(320);
  expect(panelBounds.y + panelBounds.height).toBe(740);
  await sheet.getByRole("button", { name: "Show 1 work" }).click();
  await expect(filters).toBeFocused();
  for (const view of ["Compact", "List"] as const) {
    await page.getByRole("button", { name: view }).click();
    await expect(page).toHaveURL(new RegExp(`[?&]view=${view.toLowerCase()}(?:&|$)`));
    await sweep(page, `Library, ${view.toLowerCase()} view`);
  }

  // Table view: a few titles, one long enough to wrap in the title column at 320 px.
  for (const title of ["E2E Phone Table Short", `E2E Phone Table ${"Extraordinarily Long Title ".repeat(4).trim()}`, "E2E Phone Table Third"]) {
    await apiJson(page, "POST", "/api/v1/catalog-entries", {
      work: { mode: "new", type: "BOOK", title, metadata_state: "PROVISIONAL" },
      release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "HARDCOVER", quantity: 1 }] },
    });
  }
  await visit(page, "/library?view=table", () => expect(page.getByRole("table").getByRole("link", { name: /E2E Phone Table Short/ })).toBeVisible());
  await sweep(page, "Library, table view");

  await visit(page, `/works/${created.work.id}`, () => expect(page.getByRole("region", { name: "Ownership and shelves" })).toBeVisible());
  await expect(page.getByRole("region", { name: "Ownership and shelves" })).toContainText(shelf.name);
  await sweep(page, "Work overview");
  await page.getByRole("button", { name: "View editions" }).click();
  await sweep(page, "Work editions");

  await page.getByRole("tab", { name: "Metadata & IDs" }).click();
  await page.getByRole("button", { name: "Search by title" }).click();
  await page.getByRole("button", { name: "+ Add identifier" }).click();
  await sweep(page, "Work metadata search and identifier form");
  await page.getByRole("button", { name: "Edit work" }).click();
  await expect(page.getByRole("dialog", { name: "Edit work" })).toBeVisible();
  await sweep(page, "Work edit sheet");
  await page.keyboard.press("Escape");

  await page.getByRole("tab", { name: "Photos 2" }).click();
  await expect(panel.getByTestId("photo")).toHaveCount(2);
  await panel.getByRole("button", { name: "Add photo" }).click();
  await sweep(page, "Photo upload sheet");
  await page.keyboard.press("Escape");
  await panel.getByRole("button", { name: /^Open / }).first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await sweep(page, "Photo viewer and management");
  await page.getByRole("dialog").getByRole("button", { name: "Delete photo" }).click();
  await expect(page.getByRole("dialog", { name: "Delete this photo?" })).toBeVisible();
  await sweep(page, "Delete photo confirmation");

  await visit(page, `/releases/${created.release.id}`, () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Release details");
  await page.getByRole("button", { name: "Edit release" }).click();
  await sweep(page, "Release edit sheet");
  await page.keyboard.press("Escape");
  await page.getByRole("tab", { name: "Metadata & IDs" }).click();
  await page.getByRole("button", { name: "+ Add identifier" }).click();
  await sweep(page, "Release metadata and identifiers");
  await page.getByRole("tab", { name: "Photos 0" }).click();
  await sweep(page, "Release photos");

  // Screens a seeded database never shows: the library with nothing in it, and a copy form with no
  // locations or providers (the shared e2e database always has both). Their API answers are emptied.
  await page.route("**/api/v1/search?*", async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, json: { ...(await res.json()), items: [], total: 0 } });
  });
  await visit(page, "/library", () => expect(page.getByText("Nothing in the library yet.")).toBeVisible());
  await sweep(page, "Library, empty");
  await visit(page, "/", () => expect(page.getByRole("link", { name: "Add your first title" })).toBeVisible());
  await sweep(page, "Home, empty");
  await page.unroute("**/api/v1/search?*");
  await page.route("**/api/v1/reference-data", async (route) => {
    const res = await route.fetch();
    await route.fulfill({ response: res, json: { ...(await res.json()), locations: [], digital_providers: [] } });
  });
  await visit(page, `/releases/${created.release.id}`, () => expect(page.getByRole("button", { name: "Add another copy" })).toBeVisible());
  await page.getByRole("button", { name: "Add another copy" }).click();
  await expect(page.getByRole("link", { name: "Add one under Places" }).first()).toBeVisible();
  await sweep(page, "Release detail, copy form with no locations");
  await page.unroute("**/api/v1/reference-data");
  await visit(page, `/holdings/${created.holding.id}`, () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Holding details");
  await page.getByRole("button", { name: "Edit copy" }).click();
  await sweep(page, "Holding edit sheet");
  await page.keyboard.press("Escape");
  await page.getByRole("tab", { name: "Photos 0" }).click();
  await sweep(page, "Holding photos");

  await visit(page, "/add", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Add");
  const save = page.getByRole("button", { name: "Save", exact: true });
  await expect(save).toBeInViewport({ ratio: 1 });
  await page.getByRole("button", { name: "Paperback", exact: true }).click();
  await page.getByRole("button", { name: "Add creator" }).click();
  await page.getByRole("button", { name: /^Barcodes & IDs/ }).click();
  await page.getByRole("button", { name: "Add barcode or ID" }).click();
  await page.getByRole("button", { name: "Owner, dates & purchase" }).click();
  await page.getByLabel("Type", { exact: true }).selectOption("TV_SERIES");
  await page.getByRole("button", { name: "Add season" }).click();
  await sweep(page, "Add with optional details and rows");
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(save).toBeInViewport({ ratio: 1 });
  await page.addInitScript(() => {
    if (navigator.mediaDevices) {
      navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("Camera permission denied", "NotAllowedError"); };
    }
  });
  await visit(page, "/scan", () => expect(page.getByRole("textbox", { name: "Enter code" })).toBeVisible());
  await sweep(page, "Scan fallback");
  await page.getByRole("textbox", { name: "Enter code" }).fill(isbn13("977777777"));
  await page.getByRole("button", { name: "Look up" }).click();
  const scanResult = page.getByRole("dialog", { name: "Scan result" });
  await scanResult.getByRole("button", { name: "Create manually" }).click();
  await sweep(page, "Scan confirmation");
  await expect(scanResult.getByRole("button", { name: "Add this copy" })).toBeInViewport({ ratio: 1 });
  await scanResult.getByRole("button", { name: "Skip" }).click();
  await page.getByRole("button", { name: "Recent (1)", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Recent scans" })).toBeVisible();
  await sweep(page, "Recent scans");
  await visit(page, "/places", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Places");
  for (const [tab, add, form] of [
    ["Locations", "location", "Add location"],
    ["Digital providers", "provider", "Add provider"],
    ["Formats", "format", "Add custom format"],
  ] as const) {
    await page.getByRole("tab", { name: tab }).click();
    const panel = page.getByRole("tabpanel", { name: tab });
    await expect(panel.getByRole("form", { name: form })).toBeHidden();
    await panel.getByRole("button", { name: `+ Add ${add}` }).click();
    await expect(panel.getByRole("form", { name: form })).toBeVisible();
    await sweep(page, `Places, add ${add}`);
    await panel.getByRole("button", { name: "Hide form" }).click();
  }
  await visit(page, `/locations/${shelf.id}`, () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Location detail");
  await visit(page, "/settings", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Settings, general");
  for (const name of ["People & Agents", "Metadata & AI", "Backups", "Display"]) {
    await page.getByRole("tab", { name }).click();
    await expect(page.getByRole("tabpanel", { name })).toBeVisible();
    await sweep(page, `Settings, ${name}`);
  }

  // M5 activity screens: a reader with a book in progress (tied to a copy) and a finished series.
  const reader = await apiJson<{ id: string }>(page, "POST", "/api/v1/people", { display_name: "E2E Sweep Reader" });
  const series = await apiJson<{ id: string }>(page, "POST", "/api/v1/works", { type: "TV_SERIES", title: "E2E Sweep Series", metadata_state: "PROVISIONAL" });
  const unread = await apiJson<{ id: string }>(page, "POST", "/api/v1/works", { type: "BOOK", title: "E2E Sweep Unread", metadata_state: "PROVISIONAL" });
  const inProgress = await apiJson<{ id: string }>(page, "POST", "/api/v1/activity-sessions", { person_id: reader.id, work_id: created.work.id, state: "READING", holding_id: created.holding.id });
  await apiJson(page, "POST", "/api/v1/activity-sessions", { person_id: reader.id, work_id: series.id, state: "COMPLETED", completed_on: "2025-02-01" });
  const me = await apiJson<{ user: { person_id: string } }>(page, "GET", "/api/v1/auth/me");
  await apiJson(page, "POST", "/api/v1/activity-sessions", { person_id: me.user.person_id, work_id: created.work.id, state: "READING" });
  await apiJson(page, "POST", "/api/v1/activity-sessions", { person_id: me.user.person_id, work_id: series.id, state: "PLAN_TO_WATCH" });
  await visit(page, "/", () => expect(page.getByRole("region", { name: "Up next" }).getByRole("link", { name: "E2E Sweep Series" })).toBeVisible());
  await expect(page.getByRole("region", { name: "Continue reading & watching" }).getByRole("button", { name: /^Finish/ })).toBeVisible();
  await sweep(page, "Home, populated");
  await visit(page, `/activity?person=${reader.id}`, () => expect(page.getByRole("list", { name: "In progress" })).toBeVisible());
  await sweep(page, "Activity, in progress");
  await page.getByRole("tab", { name: /Timeline/ }).click();
  await expect(page.getByRole("list", { name: "Timeline" })).toBeVisible();
  await sweep(page, "Activity, timeline");
  await visit(page, "/activity?person=all", () => expect(page.getByRole("list", { name: "Household" })).toBeVisible());
  await sweep(page, "Activity, household");
  await visit(page, `/works/${created.work.id}`, () => expect(page.getByRole("region", { name: "Reading" })
    .getByRole("button", { name: "Mark finished: E2E Phone Sweep (E2E Sweep Reader)", exact: true })).toBeVisible());
  await sweep(page, "Work detail, reading panel");
  await visit(page, `/works/${series.id}`, () => expect(page.getByRole("region", { name: "Watching" }).getByText("Watched (whole series)")).toBeVisible());
  await sweep(page, "Work detail, series watched");
  await visit(page, `/works/${unread.id}`, () => expect(page.getByRole("region", { name: "Reading" })).toBeVisible());
  await page.getByRole("region", { name: "Reading" }).getByRole("button", { name: "Log with dates or a copy" }).click();
  await expect(page.getByRole("form", { name: /^Log for / })).toBeVisible();
  await sweep(page, "Work detail, log form");
  await visit(page, `/activity/sessions/${inProgress.id}`, () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Activity session");
  await page.getByRole("button", { name: "Correct dates or copy" }).click();
  const editor = page.getByRole("dialog", { name: "Edit dates and details" });
  await expect(editor.getByRole("form", { name: "Edit dates and details" })).toBeVisible();
  await sweep(page, "Activity session, edit sheet");
  await page.keyboard.press("Escape");
  await expect(editor).toBeHidden();
  await visit(page, "/settings/people", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "People and accounts");
  const users = await apiJson<{ items: { id: string }[] }>(page, "GET", "/api/v1/users");
  await visit(page, `/settings/users/${users.items[0]!.id}`, () => expect(page.getByRole("form", { name: "Profile access" })).toBeVisible());
  await sweep(page, "Account admin");

  // M6-07 Settings -> Agents: each wizard step, a just-issued token with its snippets, the list,
  // one token's page and its revoke confirmation.
  await visit(page, "/settings/agents", () => expect(page.getByRole("heading", { level: 1, name: "Agents" })).toBeVisible());
  await page.getByRole("button", { name: "Issue a token" }).click();
  const wizard = page.getByRole("form", { name: "Issue a token" });
  await wizard.getByLabel("Agent name").fill("e2e-sweep");
  await wizard.getByLabel("Sponsor").selectOption({ index: 1 });
  await sweep(page, "Agents, issue step 1");
  await wizard.getByRole("button", { name: "Next" }).click();
  await expect(wizard.getByRole("checkbox", { name: /Read the catalog/ })).toBeVisible();
  await sweep(page, "Agents, issue step 2 (scopes)");
  await wizard.getByRole("button", { name: "Next" }).click();
  await expect(wizard.getByLabel("Default person (optional)")).toBeVisible();
  await sweep(page, "Agents, issue step 3 (people)");
  await wizard.getByRole("button", { name: "Issue token" }).click();
  await expect(page.getByLabel("Token (shown once)")).toBeVisible();
  await expect(page.getByTestId("snippet-text")).toBeVisible();
  await sweep(page, "Agents, token issued with snippets");
  await page.getByRole("button", { name: "Done, I have stored it" }).click();
  await expect(page.getByRole("link", { name: "Manage e2e-sweep" })).toBeVisible();
  await sweep(page, "Agents list");
  await page.getByRole("link", { name: "Manage e2e-sweep" }).click();
  await expect(page.getByRole("form", { name: "Edit agent" })).toBeVisible();
  await sweep(page, "Agent detail");
  await page.getByRole("button", { name: "Revoke" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await sweep(page, "Agent revoke confirmation");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();

  // M6-06 review: the queue, and a stale proposal with evidence (a photo, a long identifier and a
  // provider URL as text) whose conflict choices and value editors are open. The admin files it
  // directly, so the page also shows break-glass and withdraw; a person then edits the title.
  const reviewed = await apiJson<{ id: string; revision: number }>(page, "POST", "/api/v1/works", { type: "BOOK", title: "E2E Sweep Review", metadata_state: "PROVISIONAL" });
  const photo = (await apiJson<{ images: { items: { id: string }[] } }>(page, "GET", `/api/v1/works/${created.work.id}`)).images.items[0]!.id;
  const proposal = await apiJson<{ id: string }>(page, "POST", "/api/v1/proposals", {
    rationale: `The title page reads differently. ${"A long rationale that has to wrap on a small phone. ".repeat(3)}`,
    evidence: {
      identifiers: [{ scheme: "CUSTOM", value: "AN-UNBROKEN-IDENTIFIER-WIDER-THAN-A-SMALL-PHONE-SCREEN-012345678" }],
      image_ids: [photo],
      provider_refs: [{ provider: "openlibrary", ref: "OL1234567W", url: "https://openlibrary.org/works/OL1234567W/a-very-long-slug-that-does-not-break" }],
      notes: "Checked against the shelf.",
    },
    operations: [
      {
        command: "UpdateWork",
        target_entity_type: "work",
        target_id: reviewed.id,
        expected_revision: reviewed.revision,
        payload: { title: "E2E Sweep Review (proposed)", description: "Proposed blurb", creators: [{ name: "Proposed Author", role: "AUTHOR" }] },
      },
    ],
  });
  await apiJson(page, "PATCH", `/api/v1/works/${reviewed.id}`, { title: "E2E Sweep Review (person)" }, { headers: { "If-Match": `"${reviewed.revision}"` } });
  await visit(page, "/review", () => expect(page.getByRole("list", { name: "Proposals" })).toBeVisible());
  await sweep(page, "Review queue");
  await visit(page, `/review/${proposal.id}`, () => expect(page.getByRole("group", { name: "Resolve Title" })).toBeVisible());
  await expect(page.getByRole("img", { name: "Evidence photo 1" })).toBeVisible();
  await sweep(page, "Review detail, stale with conflict choices");
  const decisions = page.getByRole("group", { name: "Proposal decisions" });
  await expect(decisions.getByRole("button", { name: "Withdraw" })).toBeInViewport({ ratio: 1 });
  await page.evaluate(() => window.scrollBy(0, 400));
  await expect(decisions.getByRole("button", { name: "Withdraw" })).toBeInViewport({ ratio: 1 });
  await page.setViewportSize({ width: 360, height: 740 });
  await page.getByRole("button", { name: "Change the proposed values" }).click();
  await expect(page.getByLabel("Proposed creators")).toBeVisible();
  await sweep(page, "Review detail, value editors open");
  await page.setViewportSize({ width: 360, height: 740 });
  await decisions.getByRole("button", { name: "Withdraw" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await sweep(page, "Review withdraw confirmation");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();

  await visit(page, "/account", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "Account");
  await visit(page, "/library", () => expect(page.getByRole("button", { name: /^More/ })).toBeVisible());
  await page.getByRole("button", { name: /^More/ }).click();
  await expect(page.getByRole("dialog", { name: "More" }).getByRole("link", { name: "Account" })).toBeVisible();
  await sweep(page, "More sheet open");

  await visit(page, "/about/data-sources", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "About data sources");
  await visit(page, "/help/https", () => expect(page.getByRole("heading", { level: 1 })).toBeVisible());
  await sweep(page, "HTTPS help");
});

test("setup page states: 44 px tap targets and no horizontal scroll at 360 and 320 px", async ({ page }) => {
  // First-run setup is reachable only while no admin exists; its status and the claim are answered
  // locally, so this checks the page's controls without touching the shared database.
  await page.route("**/api/v1/setup", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: { setup_required: true } })
      : route.fulfill({
          status: 201,
          json: {
            user: { id: "u1", username: "ada", display_name: "Ada", role: "admin", can_review: false, person_id: "p1" },
            csrf_token: "not-a-real-token",
            session: { idle_expires_at: "2099-01-01T00:00:00Z", absolute_expires_at: "2099-01-01T00:00:00Z" },
            notice: null,
            book_lookups: { requested: false, enabled: false, read_only: false, offline: false },
            warnings: [],
          },
        }),
  );
  await visit(page, "/setup", () => expect(page.getByRole("heading", { name: "Welcome to Slipcase" })).toBeVisible());
  await sweep(page, "Setup");
  await page.getByText("Advanced", { exact: true }).click();
  await expect(page.getByLabel("Time zone")).toBeVisible();
  await sweep(page, "Setup, Advanced open");
  // A setup link opened on another page (a real load; the redirect keeps the fragment).
  await visit(page, "/login#code=7KQ2-M9XA-4VTD", () => expect(page.getByText(/Filled in from your setup link/)).toBeVisible());
  await sweep(page, "Setup, from a setup link");
  await page.getByLabel("Display name").fill("Ada");
  await page.getByLabel("Username").fill("ada");
  await page.getByLabel("Password").fill("correct horse battery staple");
  await page.getByRole("checkbox", { name: /Look up book details/ }).uncheck();
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "You are set up" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings, Metadata sources" })).toBeVisible();
  await sweep(page, "Setup, done (lookups off)");
});
