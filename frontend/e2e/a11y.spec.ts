import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Browser, type Page } from "@playwright/test";
import { apiJson, asAgent, ensureLocation, issueAgentToken, isbn13, login, loginAs, makeJpeg } from "./support";

// M8-07: axe-core on every main screen, as admin and as a viewer, in the light and the dark theme, at
// desktop width (project a11y-desktop) and phone width (a11y-phone). A screen passes when axe reports
// no `serious` or `critical` violation of any rule it runs by default (WCAG 2.x A/AA, best practices).
// No rule is disabled. `minor`/`moderate` findings are logged to the test output but do not fail:
// they are advisory in axe's own scale.
//
// The theme follows `prefers-color-scheme` (there is no toggle), so a scheme is emulated per test.
// Reduced motion is on so that no colour transition is mid-flight when contrast is measured.

const VIEWER = { username: "a11y-viewer", password: "a11y-viewer-password-1" };

interface Fixture {
  work: string;
  release: string;
  holding: string;
  series: string;
  session: string;
  reader: string;
  proposal: string;
  location: string;
  agent: string;
}

let fx: Fixture;

/** Everything the tours below need, made through the API as the admin. Runs once per project. */
async function arrange(browser: Browser, baseURL: string): Promise<Fixture> {
  const context = await browser.newContext({ baseURL });
  const page = await context.newPage();
  try {
    await login(page);
    await ensureLocation(page, "E2E Shelf");
    const locations = await apiJson<{ items: { id: string; name: string }[] }>(page, "GET", "/api/v1/locations?limit=200");
    const location = locations.items.find((l) => l.name === "E2E Shelf")!.id;
    const tag = randomUUID().slice(0, 6);
    const created = await apiJson<{ work: { id: string }; release: { id: string }; holding: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
      work: { mode: "new", type: "BOOK", title: `A11y Book ${tag}`, original_year: 1999, creators: [{ name: "A11y Author", role: "AUTHOR" }], metadata_state: "VERIFIED" },
      release: { mode: "new", display_name: "Paperback", release_year: 2001, identifiers: [{ scheme: "ISBN_13", value: isbn13(String(Math.floor(Math.random() * 1e9)).padStart(9, "0")) }], formats: [{ code: "PAPERBACK", quantity: 1 }] },
      holding: { ownership_kind: "PHYSICAL", location_id: location, condition: "GOOD" },
    });
    for (const n of [1, 2]) {
      const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
      await page.goto(`/works/${created.work.id}?tab=photos`);
      await page.getByRole("region", { name: "Photos" }).getByTestId("photo-input-library").setInputFiles({ name: `a${n}.jpg`, mimeType: "image/jpeg", buffer: await makeJpeg(page) });
      expect((await upload).status()).toBe(201);
    }
    const series = await apiJson<{ id: string }>(page, "POST", "/api/v1/works", { type: "TV_SERIES", title: `A11y Series ${tag}`, metadata_state: "PROVISIONAL" });
    const film = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
      work: { mode: "new", type: "FILM", title: `A11y Film ${tag}`, metadata_state: "PROVISIONAL" },
      release: { mode: "new", metadata_state: "PROVISIONAL", formats: [{ code: "BLU_RAY", quantity: 1 }] },
    });
    expect(film.work.id).toBeTruthy();
    const reader = await apiJson<{ id: string }>(page, "POST", "/api/v1/people", { display_name: `A11y Reader ${tag}` });
    const session = await apiJson<{ id: string }>(page, "POST", "/api/v1/activity-sessions", { person_id: reader.id, work_id: created.work.id, state: "READING", holding_id: created.holding.id });
    await apiJson(page, "POST", "/api/v1/activity-sessions", { person_id: reader.id, work_id: series.id, state: "COMPLETED", completed_on: "2025-02-01" });

    // A pending proposal from an agent, so the review queue and a review page have something to show.
    const token = await issueAgentToken(page, `a11y-${tag}`, ["catalog:read", "proposals:write"]);
    const target = await apiJson<{ id: string; revision: number }>(page, "POST", "/api/v1/works", { type: "BOOK", title: `A11y Review ${tag}`, metadata_state: "PROVISIONAL" });
    const proposal = await asAgent<{ id: string }>(
      page,
      token,
      "POST",
      "/api/v1/proposals",
      {
        rationale: "The title page reads differently.",
        evidence: { identifiers: [{ scheme: "ISBN_13", value: "9780000000002" }], notes: "Read off the title page." },
        operations: [{ command: "UpdateWork", target_entity_type: "work", target_id: target.id, expected_revision: target.revision, payload: { title: `A11y Review ${tag} (agent)`, description: "Agent blurb" } }],
      },
      201,
    );

    const users = await apiJson<{ items: { username: string }[] }>(page, "GET", "/api/v1/users?limit=200");
    if (!users.items.some((u) => u.username === VIEWER.username)) {
      await apiJson(page, "POST", "/api/v1/users", { username: VIEWER.username, password: VIEWER.password, display_name: "A11y Viewer", role: "viewer", can_review: false, create_person: true }, { idempotent: false });
    }
    const agents = await apiJson<{ items: { id: string; name: string }[] }>(page, "GET", "/api/v1/agent-tokens");
    return { work: created.work.id, release: created.release.id, holding: created.holding.id, series: series.id, session: session.id, reader: reader.id, proposal: proposal.id, location, agent: agents.items.find((a) => a.name === `a11y-${tag}`)!.id };
  } finally {
    await context.close();
  }
}

/** Serious and critical violations, one entry per rule and element, with every screen it showed up on. */
class Findings {
  private readonly found = new Map<string, Set<string>>();
  add(key: string, label: string): void {
    this.found.set(key, (this.found.get(key) ?? new Set()).add(label));
  }
  lines(): string[] {
    return [...this.found].map(([key, screens]) => `${key}\n      on: ${[...screens].join("; ")}`);
  }
}

/** Runs axe and records every serious or critical violation under `label`. */
async function check(page: Page, label: string, failures: Findings): Promise<void> {
  const results = await new AxeBuilder({ page }).analyze();
  for (const v of results.violations) {
    for (const n of v.nodes.slice(0, 4)) {
      const key = `[${v.impact}] ${v.id} (${v.help}) ${n.target.join(" ")} :: ${n.html.slice(0, 140)}`;
      if (v.impact === "serious" || v.impact === "critical") failures.add(key, label);
      else console.log(`advisory ${label}: ${key}`);
    }
  }
  // Contrast axe could not decide (text over an image, a gradient, a video): logged so a human can look.
  for (const v of results.incomplete.filter((i) => i.id === "color-contrast")) {
    for (const n of v.nodes.slice(0, 2)) console.log(`needs review ${label}: color-contrast ${n.target.join(" ")} :: ${n.html.slice(0, 100)}`);
  }
}

async function waitForLoadingToFinish(page: Page): Promise<void> {
  await expect(page.getByText(/^Loading…$/)).toHaveCount(0);
}

/** Opens `path`, waits for `ready`, then runs axe. */
async function screen(page: Page, label: string, path: string, ready: () => Promise<unknown>, failures: Findings): Promise<void> {
  await page.goto(path);
  await ready();
  await waitForLoadingToFinish(page);
  await check(page, label, failures);
}

const h1 = (page: Page) => page.getByRole("heading", { level: 1 }).first();

test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ browser, baseURL }) => {
  fx = await arrange(browser, baseURL!);
});

for (const scheme of ["light", "dark"] as const) {
  test.describe(`${scheme} theme`, () => {
    test.use({ colorScheme: scheme, reducedMotion: "reduce" });

    test(`admin: every main screen (${scheme})`, async ({ page }) => {
      test.setTimeout(240_000);
      const failures = new Findings();
      await login(page);

      await screen(page, "Library, cozy", "/library", () => expect(page.getByRole("link", { name: /A11y Book/ }).first()).toBeVisible(), failures);
      await screen(page, "Library, compact with filters", "/library?view=compact&type=BOOK&sort=-title", () => expect(page.getByRole("link", { name: /A11y Book/ }).first()).toBeVisible(), failures);
      const filters = page.getByRole("button", { name: "Filters, 2 active", exact: true });
      await filters.click();
      await expect(page.getByRole("dialog", { name: "Filter and sort" }).getByRole("button", { name: "Close" })).toBeFocused();
      await check(page, "Library, filters open", failures);
      await page.keyboard.press("Escape");
      await expect(filters).toBeFocused();
      await screen(page, "Library, list", "/library?view=list", () => expect(page.getByRole("link", { name: /A11y Book/ }).first()).toBeVisible(), failures);
      await screen(page, "Library, table", "/library?view=table", () => expect(page.getByRole("table")).toBeVisible(), failures);
      await screen(page, "Library, filtered to nothing", "/library?q=zzzznothingmatches", () => expect(page.getByText(/No matches for/)).toBeVisible(), failures);
      await screen(page, "Work", `/works/${fx.work}`, () => expect(page.getByRole("region", { name: "Ownership and shelves" })).toBeVisible(), failures);
      await page.getByRole("button", { name: "Edit work" }).click();
      await expect(page.getByRole("form", { name: "Edit work" })).toBeVisible();
      await check(page, "Work, edit sheet", failures);
      await page.keyboard.press("Escape");
      await page.getByRole("tab", { name: "Metadata & IDs" }).click();
      await page.getByRole("button", { name: "Search by title" }).click();
      await check(page, "Work, metadata search open", failures);
      await page.getByRole("button", { name: "+ Add identifier" }).click();
      await check(page, "Work, add identifier", failures);
      await screen(page, "Work, series", `/works/${fx.series}`, () => expect(page.getByRole("region", { name: "Watching" })).toBeVisible(), failures);
      await screen(page, "Release", `/releases/${fx.release}`, () => expect(h1(page)).toBeVisible(), failures);
      await page.getByRole("button", { name: "Edit release" }).click();
      await check(page, "Release, edit sheet", failures);
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Add another copy" }).click();
      await check(page, "Release, add-copy form", failures);
      await screen(page, "Holding", `/holdings/${fx.holding}`, () => expect(h1(page)).toBeVisible(), failures);

      await page.getByRole("button", { name: "Edit copy" }).click();
      await check(page, "Holding, edit sheet", failures);
      await page.keyboard.press("Escape");

      await page.goto(`/works/${fx.work}?tab=photos`);
      const panel = page.getByRole("region", { name: "Photos" });
      await expect(panel.getByTestId("photo")).toHaveCount(2);
      await panel.getByRole("button", { name: "Add photo" }).click();
      await check(page, "Photo upload sheet", failures);
      await page.keyboard.press("Escape");
      await panel.getByRole("button", { name: /^Open / }).first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await check(page, "Photo viewer and management", failures);
      await page.getByRole("dialog").getByRole("button", { name: "Delete photo" }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await check(page, "Delete photo confirmation", failures);
      await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();

      // Scan and Add, including the manual form and a result state.
      await screen(page, "Scan (camera live)", "/scan", () => expect(page.getByLabel("Camera preview")).toBeVisible(), failures);
      await page.getByRole("button", { name: "Enter code" }).click();
      await page.getByRole("textbox", { name: "Enter code" }).fill(isbn13("999999999"));
      await page.getByRole("button", { name: "Look up" }).click();
      const scanResult = page.getByRole("dialog", { name: "Scan result" });
      await expect(scanResult.getByTestId("state-none")).toBeVisible();
      await check(page, "Scan, no match", failures);
      await page.getByRole("button", { name: "Create manually" }).click();
      await expect(page.getByRole("form", { name: "Confirm add" })).toBeVisible();
      await check(page, "Scan, manual form", failures);
      await scanResult.getByRole("button", { name: "Skip" }).click();
      await page.getByRole("button", { name: "Recent 1" }).click();
      const recent = page.getByRole("dialog", { name: "Recent scans" });
      await expect(recent.getByTestId("recent-list")).toBeVisible();
      await check(page, "Recent scans", failures);
      await recent.getByRole("button", { name: "Close" }).click();
      await screen(page, "Add a title", "/add", () => expect(h1(page)).toBeVisible(), failures);
      await page.getByRole("button", { name: "Save" }).click();
      await check(page, "Add, validation errors", failures);

      // Activity.
      await screen(page, "Activity, household", "/activity?person=all", () => expect(page.getByRole("list", { name: "Household" })).toBeVisible(), failures);
      await screen(page, "Activity, timeline", `/activity?person=${fx.reader}&tab=timeline`, () => expect(page.getByRole("list", { name: "Timeline" })).toBeVisible(), failures);
      await screen(page, "Activity session", `/activity/sessions/${fx.session}`, () => expect(h1(page)).toBeVisible(), failures);
      await page.getByRole("button", { name: "Correct dates or copy" }).click();
      await expect(page.getByRole("dialog", { name: "Edit dates and details" }).getByRole("form")).toBeVisible();
      await check(page, "Activity session, edit sheet", failures);
      await page.keyboard.press("Escape");

      // Review queue, a proposal and its reject dialog.
      await screen(page, "Review queue", "/review", () => expect(page.getByRole("list", { name: "Proposals" })).toBeVisible(), failures);
      await screen(page, "Review proposal", `/review/${fx.proposal}`, () => expect(h1(page)).toBeVisible(), failures);
      await page.getByRole("group", { name: "Proposal decisions" }).getByRole("button", { name: "Reject" }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await check(page, "Review, reject dialog", failures);
      await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();

      // Settings: every section and sub-page.
      await screen(page, "Settings", "/settings", () => expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible(), failures);
      for (const name of ["People & Agents", "Metadata & AI", "Backups", "Display"]) {
        await page.getByRole("tab", { name }).click();
        await expect(page.getByRole("tabpanel", { name })).toBeVisible();
        await waitForLoadingToFinish(page);
        await check(page, `Settings, ${name}`, failures);
      }
      await screen(page, "Settings, people", "/settings/people", () => expect(h1(page)).toBeVisible(), failures);
      const users = await apiJson<{ items: { id: string }[] }>(page, "GET", "/api/v1/users");
      await screen(page, "Settings, one account", `/settings/users/${users.items[0]!.id}`, () => expect(page.getByRole("form", { name: "Profile access" })).toBeVisible(), failures);
      await screen(page, "Settings, agents", "/settings/agents", () => expect(page.getByRole("heading", { level: 1, name: "Agents" })).toBeVisible(), failures);
      await page.getByRole("button", { name: "Issue a token" }).click();
      await expect(page.getByRole("form", { name: "Issue a token" })).toBeVisible();
      await check(page, "Settings, agents, issue a token", failures);
      await screen(page, "Settings, one agent", `/settings/agents/${fx.agent}`, () => expect(page.getByRole("form", { name: "Edit agent" })).toBeVisible(), failures);
      await page.getByRole("button", { name: "Revoke" }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await check(page, "Settings, revoke dialog", failures);
      await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
      await screen(page, "Places", "/places", () => expect(h1(page)).toBeVisible(), failures);
      await page.getByRole("button", { name: "+ Add location" }).click();
      await expect(page.getByRole("form", { name: "Add location" })).toBeVisible();
      await check(page, "Places, add location", failures);
      await screen(page, "Place", `/locations/${fx.location}`, () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Account", "/account", () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "About data sources", "/about/data-sources", () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "HTTPS help", "/help/https", () => expect(h1(page)).toBeVisible(), failures);

      // The More sheet on small screens.
      await page.goto("/library");
      const more = page.getByRole("button", { name: /^More/ });
      await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
      if (await more.isVisible()) {
        await more.click();
        await expect(page.getByRole("dialog", { name: "More" }).getByRole("link", { name: "Account" })).toBeVisible();
        await check(page, "More sheet open", failures);
      }

      // Error states: an unknown route, a Work that does not exist, and a failing API.
      await screen(page, "Error, unknown page", "/no-such-page", () => expect(page.getByText("That page does not exist.")).toBeVisible(), failures);
      await page.goto("/works/00000000-0000-4000-8000-000000000000");
      await expect(page.getByRole("alert").or(page.getByText(/not found|does not exist/i)).first()).toBeVisible();
      await waitForLoadingToFinish(page);
      await check(page, "Error, Work not found", failures);
      await page.route("**/api/v1/search?*", (route) => route.fulfill({ status: 500, json: { error: { code: "INTERNAL", message: "Something went wrong." } } }));
      await screen(page, "Error, library API failing", "/library", () => expect(page.getByRole("alert").first()).toBeVisible(), failures);
      await page.unroute("**/api/v1/search?*");

      expect(failures.lines(), `axe, admin, ${scheme}:\n${failures.lines().join("\n")}`).toEqual([]);
    });

    test(`viewer: screens a read-only account reaches (${scheme})`, async ({ page }) => {
      test.setTimeout(120_000);
      const failures = new Findings();
      await loginAs(page, VIEWER.username, VIEWER.password);
      await screen(page, "Library, cozy", "/library", () => expect(page.getByRole("link", { name: /A11y Book/ }).first()).toBeVisible(), failures);
      await screen(page, "Library, table", "/library?view=table", () => expect(page.getByRole("table")).toBeVisible(), failures);
      await screen(page, "Work", `/works/${fx.work}`, () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Release", `/releases/${fx.release}`, () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Holding", `/holdings/${fx.holding}`, () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Activity", "/activity", () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Account", "/account", () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Place", `/locations/${fx.location}`, () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "About data sources", "/about/data-sources", () => expect(h1(page)).toBeVisible(), failures);
      // Routes a viewer may not use send them to the library or say so; the page they land on is checked too.
      await screen(page, "Review (no access)", "/review", () => expect(h1(page)).toBeVisible(), failures);
      const redirectedToLibrary = async () => {
        await expect(page).toHaveURL(/\/library/);
        await expect(page.getByRole("link", { name: /A11y Book/ }).first()).toBeVisible();
      };
      await screen(page, "Scan (redirected)", "/scan", redirectedToLibrary, failures);
      await screen(page, "Settings (redirected)", "/settings", redirectedToLibrary, failures);
      await page.goto("/library");
      const more = page.getByRole("button", { name: /^More/ });
      await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
      if (await more.isVisible()) {
        await more.click();
        await expect(page.getByRole("dialog", { name: "More" }).getByRole("link", { name: "Account" })).toBeVisible();
        await check(page, "More sheet open", failures);
      }
      await screen(page, "Error, unknown page", "/no-such-page", () => expect(page.getByText("That page does not exist.")).toBeVisible(), failures);
      expect(failures.lines(), `axe, viewer, ${scheme}:\n${failures.lines().join("\n")}`).toEqual([]);
    });

    test(`signed out: login, setup and their errors (${scheme})`, async ({ page }) => {
      const failures = new Findings();
      await screen(page, "Login", "/login", () => expect(h1(page)).toBeVisible(), failures);
      await screen(page, "Login, session expired", "/login?expired=1", () => expect(page.getByText(/session expired/i)).toBeVisible(), failures);
      await page.getByLabel("Username").fill("nobody");
      await page.getByLabel("Password").fill("wrong-password-1");
      await page.getByRole("button", { name: /sign in/i }).click();
      await expect(page.getByRole("alert").first()).toBeVisible();
      await check(page, "Login, wrong password", failures);
      // First-run setup is only reachable while no admin exists; its status call is answered locally.
      await page.route("**/api/v1/setup", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { setup_required: true } }) : route.continue()));
      await screen(page, "Setup", "/setup", () => expect(page.getByRole("heading", { name: "Welcome to Slipcase" })).toBeVisible(), failures);
      await page.getByRole("button", { name: "Create account" }).click();
      await check(page, "Setup, validation errors", failures);
      await page.getByText("Advanced", { exact: true }).click();
      await expect(page.getByLabel("Time zone")).toBeVisible();
      await check(page, "Setup, Advanced open", failures);
      // A setup link (opened on another page, so this is a real load and the redirect keeps the
      // fragment): the code is filled in, then the fragment leaves the address bar.
      await screen(page, "Setup, from a setup link", "/login#code=7KQ2-M9XA-4VTD", () => expect(page.getByText(/Filled in from your setup link/)).toBeVisible(), failures);
      await expect(page.getByLabel("Setup code")).toHaveValue("7KQ2-M9XA-4VTD");
      await expect(page).toHaveURL(/\/setup$/);
      expect(failures.lines(), `axe, signed out, ${scheme}:\n${failures.lines().join("\n")}`).toEqual([]);
    });
  });
}
