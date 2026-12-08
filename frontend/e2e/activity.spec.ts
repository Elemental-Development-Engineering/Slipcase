import { randomUUID } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import { apiJson, login } from "./support";

// The M5 gate through the real UI and backend: two people log the same book, one rereads it, an
// unowned book is logged, switching profile shows separate histories, and a person without a
// grant can neither see nor edit someone else's history.

const BEN_USER = "e2eben";
const BEN_PASSWORD = "e2e ben household passphrase";

type Session = { id: string; person: { id: string; display_name: string }; state: string; holding: unknown; release: unknown; completed_on: string | null };

async function loginAs(page: Page, username: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await expect(page.getByRole("link", { name: "Activity" })).toBeVisible();
}

async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: /^Sign out/ }).click();
  await expect(page.getByLabel("Username")).toBeVisible();
}

/** Status of a same-origin call made from the page (for the negative checks). */
async function apiStatus(page: Page, method: "GET" | "PATCH", url: string, data?: unknown): Promise<number> {
  return page.evaluate(
    async ({ method, url, data, key }) => {
      const me = (await (await fetch("/api/v1/auth/me")).json()) as { csrf_token: string };
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": me.csrf_token, "Idempotency-Key": key, "If-Match": '"1"' },
        ...(data !== undefined && { body: JSON.stringify(data) }),
      });
      return res.status;
    },
    { method, url, data, key: randomUUID() },
  );
}

async function sessionsOf(page: Page, workId: string): Promise<Session[]> {
  return (await apiJson<{ items: Session[] }>(page, "GET", `/api/v1/activity-sessions?work_id=${workId}&limit=200`)).items;
}

test("two people, a reread and an unowned book: separate histories and no ungranted access", async ({ page }) => {
  await login(page);

  // People and an account, through the admin UI.
  await page.goto("/settings/people");
  const addPerson = page.getByRole("form", { name: "Add a person" });
  await addPerson.getByLabel("Name").fill("E2E Ada");
  await addPerson.getByRole("button", { name: "Add person" }).click();
  await expect(page.getByRole("region", { name: "People" }).getByText("E2E Ada", { exact: true })).toBeVisible();

  const addUser = page.getByRole("form", { name: "Add an account" });
  await addUser.getByLabel("Username").fill(BEN_USER);
  await addUser.getByLabel("Display name").fill("E2E Ben");
  await addUser.getByLabel("Password").fill(BEN_PASSWORD);
  await expect(addUser.getByLabel("Create a person with the same name")).toBeChecked();
  await addUser.getByRole("button", { name: "Add account" }).click();
  await expect(page.getByText(`Account ${BEN_USER} created`)).toBeVisible();
  await expect(page.getByRole("link", { name: new RegExp(`\\(${BEN_USER}\\)`) })).toBeVisible();

  const people = await apiJson<{ items: { id: string; display_name: string }[] }>(page, "GET", "/api/v1/people?limit=200");
  const ada = people.items.find((p) => p.display_name === "E2E Ada")!;
  const ben = people.items.find((p) => p.display_name === "E2E Ben")!;

  // An owned book and an unowned one (a bare Work: no edition, no copy).
  const shared = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title: "E2E Shared Book", metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "PAPERBACK", quantity: 1 }] },
    holding: { ownership_kind: "PHYSICAL" },
  });
  const unownedWork = await apiJson<{ id: string }>(page, "POST", "/api/v1/works", { type: "BOOK", title: "E2E Borrowed Book", metadata_state: "PROVISIONAL" });
  const unowned = { work: unownedWork };

  // Both read the shared book: one click each, no date.
  await page.goto(`/works/${shared.work.id}`);
  const reading = page.getByRole("region", { name: "Reading" });
  await reading.getByLabel("Logging for").selectOption({ label: "E2E Ada" });
  await reading.getByRole("button", { name: "Already read it" }).click();
  await expect(reading.getByRole("listitem", { name: /E2E Ada/ }).getByText("Read", { exact: true })).toBeVisible();
  await reading.getByLabel("Logging for").selectOption({ label: "E2E Ben" });
  await reading.getByRole("button", { name: "Already read it" }).click();
  await expect(reading.getByRole("listitem", { name: /E2E Ben/ }).getByText("Read", { exact: true })).toBeVisible();

  // Ada rereads it: a new session, then one-click finish.
  await reading.getByRole("button", { name: "Read again: E2E Shared Book (E2E Ada)" }).click();
  await expect(reading.getByRole("listitem", { name: /E2E Ada/ }).getByText("Reading", { exact: true })).toBeVisible();
  await reading.getByRole("button", { name: "Mark finished: E2E Shared Book (E2E Ada)" }).click();
  await expect(reading.getByRole("listitem", { name: /E2E Ada/ }).getByText(/Read twice/)).toBeVisible();

  const onShared = await sessionsOf(page, shared.work.id);
  expect(onShared.filter((s) => s.person.id === ada.id).map((s) => s.state)).toEqual(["COMPLETED", "COMPLETED"]);
  expect(onShared.filter((s) => s.person.id === ben.id).map((s) => s.state)).toEqual(["COMPLETED"]);
  expect(onShared.every((s) => s.completed_on === null)).toBe(true); // no invented dates

  // The unowned book, with a date picked in the form and no copy.
  await page.goto(`/works/${unowned.work.id}`);
  await expect(reading.getByText(/No copy is owned/)).toBeVisible();
  await reading.getByLabel("Logging for").selectOption({ label: "E2E Ada" });
  await reading.getByRole("button", { name: "Log with dates or a copy" }).click();
  const form = page.getByRole("form", { name: "Log for E2E Ada" });
  await form.getByLabel("Finished on", { exact: true }).fill("2025-03-20");
  await form.getByRole("button", { name: "Log it" }).click();
  await expect(reading.getByRole("listitem", { name: /E2E Ada/ })).toBeVisible();
  const onUnowned = await sessionsOf(page, unowned.work.id);
  expect(onUnowned).toHaveLength(1);
  expect(onUnowned[0]).toMatchObject({ state: "COMPLETED", completed_on: "2025-03-20", holding: null, release: null });

  // Switching profile on the Activity page shows each person's own history.
  await page.goto("/activity");
  const whose = page.getByRole("group", { name: "Whose activity" });
  await whose.getByRole("button", { name: "E2E Ada" }).click();
  await page.getByRole("tab", { name: /Timeline/ }).click();
  await expect(page).toHaveURL(new RegExp(`person=${ada.id}&tab=timeline`));
  const timeline = page.getByRole("list", { name: "Timeline" });
  await expect(timeline.getByRole("link", { name: "E2E Shared Book" })).toHaveCount(2);
  await expect(timeline.getByRole("link", { name: "E2E Borrowed Book" })).toHaveCount(1);
  await whose.getByRole("button", { name: "E2E Ben" }).click();
  await expect(page.getByRole("tab", { name: /Timeline/, selected: true })).toBeVisible();
  await expect(timeline.getByRole("link", { name: "E2E Shared Book" })).toHaveCount(1);
  await expect(timeline.getByRole("link", { name: "E2E Borrowed Book" })).toHaveCount(0);

  // Ben signs in: only his own profile, only his own history.
  await signOut(page);
  await loginAs(page, BEN_USER, BEN_PASSWORD);
  await page.goto("/activity");
  await expect(whose.getByRole("button", { name: "E2E Ben", pressed: true })).toBeVisible();
  await expect(whose.getByRole("button")).toHaveCount(2);
  await page.getByRole("tab", { name: /Timeline/ }).click();
  await expect(page.getByRole("list", { name: "Timeline" }).getByRole("link", { name: "E2E Shared Book" })).toHaveCount(1);
  await expect(page.getByText("E2E Borrowed Book")).toHaveCount(0);
  await page.goto(`/works/${shared.work.id}`);
  await expect(reading.getByRole("listitem", { name: /E2E Ben/ })).toBeVisible();
  await expect(reading.getByText("E2E Ada")).toHaveCount(0);
  const adaSession = onShared.find((s) => s.person.id === ada.id)!;
  expect(await apiStatus(page, "GET", `/api/v1/people/${ada.id}/activity`)).toBe(403);
  expect(await apiStatus(page, "GET", `/api/v1/activity-sessions/${adaSession.id}`)).toBe(404);
  expect(await apiStatus(page, "PATCH", `/api/v1/activity-sessions/${adaSession.id}`, { completed_on: "2025-01-01" })).toBe(404);
  await page.goto(`/activity?person=${ada.id}`);
  await expect(whose.getByRole("button", { name: "E2E Ben", pressed: true })).toBeVisible(); // an ungranted ?person= is ignored

  // An admin grants Ben view access to Ada: he can now see, not edit.
  await signOut(page);
  await login(page);
  await page.goto("/settings/people");
  await page.getByRole("link", { name: new RegExp(`\\(${BEN_USER}\\)`) }).click();
  await expect(page.getByLabel("Access to E2E Ben")).toBeDisabled(); // his linked person stays edit
  await page.getByLabel("Access to E2E Ada").selectOption("view");
  await page.getByRole("button", { name: "Save access" }).click();
  await expect(page.getByText("Access saved.")).toBeVisible();
  await signOut(page);
  await loginAs(page, BEN_USER, BEN_PASSWORD);
  await page.goto("/activity");
  await whose.getByRole("button", { name: "E2E Ada (view only)" }).click();
  await page.getByRole("tab", { name: /Timeline/ }).click();
  await expect(page.getByText("You can see E2E Ada's activity but not change it.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Timeline" }).getByRole("link", { name: "E2E Shared Book" })).toHaveCount(2);
  expect(await apiStatus(page, "PATCH", `/api/v1/activity-sessions/${adaSession.id}`, { completed_on: "2025-01-01" })).toBe(403);
  await page.goto(`/works/${shared.work.id}`);
  const adaCard = reading.getByRole("listitem", { name: /E2E Ada/ });
  await expect(adaCard).toBeVisible();
  await expect(adaCard.getByRole("button")).toHaveCount(1); // only "History", no state changes
});
