import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PENDING_COUNT_KEY } from "@/app/AppShell";
import { safeNext } from "@/features/auth/LoginPage";
import { activityMe, ADA, session, sessionResponse, summary } from "./fixtures-activity";
import { page, workSummary } from "./fixtures";
import { apiError, loggedIn, meBody, mockApi, renderApp } from "./helpers";

const cover = { image_id: "i1", url_320: "/api/v1/images/i1/variant/320", width: 320, height: 480 };
const search = "GET /api/v1/search";
const personActivity = "GET /api/v1/people/p1/activity";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function matchDesktop(initial: boolean) {
  let matches = initial;
  const events = new EventTarget();
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    get matches() { return query === "(min-width: 768px)" && matches; },
    addEventListener: events.addEventListener.bind(events),
    removeEventListener: events.removeEventListener.bind(events),
  })));
  return (next: boolean, notify = true) => {
    matches = next;
    if (notify) events.dispatchEvent(new Event("change"));
  };
}

describe("Home Shelf", () => {
  it("shows the primary profile pulse, recent covers and fallbacks, and planned activity; Finish saves without inventing a date", async () => {
    const reading = session({ work: { ...session().work, cover }, started_on: "2026-11-01", revision: 3 });
    const watching = session({
      id: "s2", work: { id: "w2", type: "FILM", title: "At the Estuary" }, state: "WATCHING", activity_type: "WATCH", can_edit: false,
    });
    const planned = session({ id: "s3", work: { id: "w3", type: "BOOK", title: "Tidal Almanac" }, state: "WANT_TO_READ" });
    const recent = [workSummary({ cover, owned_holding_count: 2 }), workSummary({ id: "w4", title: "Field Notes", owned_holding_count: 0 })];
    let finished = false;
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe() },
      [search]: ({ query }) => query.has("owned") ? { body: { ...page([]), total: 15 } } : { body: page(recent) },
      [personActivity]: ({ query }) => ({
        body: {
          ...page(query.get("state")?.includes("WANT_TO_READ") ? [planned] : finished ? [watching] : [reading, watching]),
          person: ADA,
          permission: "edit",
          summary: summary({
            current: { reading: finished ? 0 : 1, watching: 1, paused: 0, want_to_read: 1, plan_to_watch: 0 },
            completed_this_year: { read: 5, watch: 3 },
          }),
        },
      }),
      "PATCH /api/v1/activity-sessions/s1": () => {
        finished = true;
        return { body: sessionResponse({ ...reading, state: "COMPLETED", revision: 4 }) };
      },
    });
    const user = userEvent.setup();
    renderApp("/");
    const main = within(await screen.findByRole("main"));
    expect(main.getByRole("heading", { name: "Home" })).toBeInTheDocument();
    expect(await main.findByRole("link", { name: "Owned 15" })).toHaveAttribute("href", "/library?owned=true");
    expect(await main.findByRole("link", { name: "In progress 2" })).toHaveAttribute("href", "/activity");
    expect(main.getByRole("link", { name: "Done in 2026 8" })).toHaveAttribute("href", "/activity");

    const current = within(await main.findByRole("region", { name: "Continue reading & watching" }));
    const bookLink = await current.findByRole("link", { name: reading.work.title });
    expect(bookLink).toHaveAttribute("href", "/works/w1");
    expect(bookLink.closest("li")?.querySelector("img")).toHaveAttribute("src", cover.url_320);
    expect(current.getByText("Reading")).toBeInTheDocument();
    expect(current.getByText(/Started Nov 1, 2026/)).toBeInTheDocument();
    expect(current.getByRole("link", { name: "See all" })).toHaveAttribute("href", "/activity");
    expect(current.getAllByRole("button", { name: /^Finish/ })).toHaveLength(1);

    const recentShelf = within(main.getByRole("region", { name: "Recently added" }));
    const photographed = await recentShelf.findByRole("link", { name: /The Lantern Keeper/ });
    expect(photographed.querySelector("img")).toHaveAttribute("src", cover.url_320);
    expect(photographed).toHaveTextContent("2×");
    expect(photographed).toHaveTextContent("Mira Example");
    const fallback = recentShelf.getByRole("link", { name: /Field Notes/ });
    expect(fallback.querySelector("img")).toBeNull();
    expect(fallback.querySelector('[aria-hidden="true"]')).toHaveTextContent("Field Notes");
    fireEvent.error(photographed.querySelector("img")!);
    expect(photographed.querySelector("img")).toBeNull();
    expect(photographed.querySelector('[aria-hidden="true"]')).toHaveTextContent("The Lantern Keeper");

    const next = within(await main.findByRole("region", { name: "Up next" }));
    expect(await next.findByRole("link", { name: planned.work.title })).toHaveAttribute("href", "/works/w3");

    await user.click(current.getByRole("button", { name: `Finish: ${reading.work.title}` }));
    expect(await main.findByText(/No finish date was recorded/)).toBeInTheDocument();
    expect(main.getByRole("link", { name: "Add the date" })).toHaveAttribute("href", "/activity/sessions/s1");
    expect(current.queryByRole("link", { name: reading.work.title })).not.toBeInTheDocument();
    expect(main.getByRole("link", { name: "In progress 1" })).toBeInTheDocument();
    const [patch] = api.callsTo("PATCH /api/v1/activity-sessions/s1");
    expect(patch?.body).toEqual({ state: "COMPLETED" });
    expect(patch?.headers.get("If-Match")).toBe('"3"');
    expect(patch?.headers.get("Idempotency-Key")).toBeTruthy();
    expect(api.callsTo(search).map(({ query }) => Object.fromEntries(query))).toEqual(expect.arrayContaining([
      { owned: "true", limit: "1" }, { sort: "-created_at", limit: "12" },
    ]));
  });

  it("shows catalog totals and first-title actions when the household has an empty library", async () => {
    const api = mockApi({ ...loggedIn, [search]: { body: page([]) } });
    renderApp("/");
    const main = within(await screen.findByRole("main"));
    expect(await main.findByRole("heading", { name: "Your shelf is ready" })).toBeInTheDocument();
    expect(main.getByRole("link", { name: "Scan a barcode" })).toHaveAttribute("href", "/scan");
    expect(main.getByRole("link", { name: "Add your first title" })).toHaveAttribute("href", "/add");
    expect(main.getByRole("link", { name: "Works 0" })).toHaveAttribute("href", "/library");
    expect(main.getByRole("link", { name: "Needs check 0" })).toHaveAttribute("href", "/library?metadata_state=NEEDS_VERIFICATION");
    expect(main.queryByRole("region", { name: "Continue reading & watching" })).not.toBeInTheDocument();
    expect(main.queryByRole("region", { name: "Up next" })).not.toBeInTheDocument();
    expect(api.callsTo(personActivity)).toHaveLength(0);
  });

  it("shares the live reviewer count with More and hides the banner once the queue is clear", async () => {
    const proposals = "GET /api/v1/proposals";
    const api = mockApi({
      ...loggedIn,
      [search]: { body: page([]) },
      "GET /api/v1/auth/me": { body: { ...meBody, effective_scopes: [...meBody.effective_scopes, "proposals:approve"] } },
      [proposals]: { body: { ...page([]), total: 2 } },
    });
    const user = userEvent.setup();
    const { qc } = renderApp("/");
    expect(await screen.findByRole("link", { name: "2 waiting for review" })).toHaveAttribute("href", "/review");
    const more = screen.getByRole("button", { name: "More, 2 waiting for review" });
    await user.click(more);
    const dialog = within(screen.getByRole("dialog", { name: "More" }));
    expect(dialog.getByRole("link", { name: "Review, 2 waiting" })).toHaveAttribute("href", "/review");
    api.set(proposals, { body: page([]) });
    await act(() => qc.invalidateQueries({ queryKey: PENDING_COUNT_KEY }));
    await waitFor(() => expect(more).toHaveAccessibleName("More"));
    expect(screen.queryByRole("link", { name: "2 waiting for review" })).not.toBeInTheDocument();
    expect(dialog.getByRole("link", { name: "Review" })).toBeInTheDocument();
  });

  it("surfaces a failed catalog request and keeps writer actions out of the viewer empty state", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe([]) },
      [search]: ({ query }) => query.has("sort") ? apiError(500, "INTERNAL", "Failed to search") : { body: page([]) },
    });
    const { qc } = renderApp("/login");
    expect(safeNext(null)).toBe("/");
    expect(safeNext("//example.com")).toBe("/");
    expect(safeNext("/works/w1")).toBe("/works/w1");
    expect(await screen.findByRole("heading", { name: "Home" })).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load recently added titles.");
    expect(screen.queryByRole("heading", { name: "Your shelf is ready" })).not.toBeInTheDocument();
    api.set(search, { body: page([]) });
    await act(() => qc.invalidateQueries({ queryKey: ["library"] }));
    expect(await screen.findByRole("heading", { name: "Your shelf is ready" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Add your first title" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Scan a barcode" })).not.toBeInTheDocument();
    expect(within(screen.getByRole("navigation", { name: "Main" })).getAllByRole("link")).toHaveLength(3);
  });
});

describe("Adaptive app shell", () => {
  it.each([true, false])("returns focus to the desktop Display button after resizing (change event before Escape: %s)", async (notify) => {
    const resize = matchDesktop(false);
    mockApi({ ...loggedIn, [search]: { body: page([]) } });
    const user = userEvent.setup();
    renderApp("/");

    const mobileTrigger = await screen.findByRole("button", { name: "Display preferences" });
    await user.click(mobileTrigger);
    const sheet = screen.getByRole("dialog", { name: "Display preferences" });
    expect(within(sheet).getByRole("button", { name: "System" })).toHaveFocus();

    // The media query can already match while its change event is still pending.
    act(() => resize(true, notify));
    expect(sheet).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(sheet).not.toBeInTheDocument();
    expect(mobileTrigger).not.toBeInTheDocument();
    const desktopTrigger = within(screen.getByRole("complementary")).getByRole("button", { name: "Display preferences" });
    expect(desktopTrigger).toHaveFocus();
  });

  it("uses mobile bottom tabs and moves between More, Display and a secondary page", async () => {
    mockApi({ ...loggedIn, [search]: { body: page([]) } });
    const user = userEvent.setup();
    renderApp("/#kept");

    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(document.querySelectorAll('nav[aria-label="Main"]')).toHaveLength(1);
    expect(within(nav).getAllByRole("link").map((link) => link.textContent)).toEqual(["Home", "Library", "Scan", "Activity"]);
    expect(within(nav).getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "page");
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(document.querySelector("a")).toBe(skip);
    expect(skip).toHaveAttribute("href", "#main");
    const hash = window.location.hash;
    await user.click(skip);
    expect(screen.getByRole("main")).toHaveFocus();
    expect(window.location.hash).toBe(hash);
    const header = within(screen.getByRole("link", { name: "Slipcase" }).closest("header")!);
    expect(header.getByRole("link", { name: "Slipcase" })).toHaveAttribute("href", "/");
    expect(header.queryByText("A", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Sign out/ })).not.toBeInTheDocument();

    const more = within(nav).getByRole("button", { name: "More" });
    await user.click(more);
    const sheet = screen.getByRole("dialog", { name: "More" });
    const moreSheet = within(sheet);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(moreSheet.getByRole("button", { name: "Sign out Ada" })).toBeInTheDocument();
    expect(sheet).toHaveAccessibleDescription("Ada · admin");
    expect(moreSheet.getByRole("link", { name: "Account" })).toBeInTheDocument();
    expect(moreSheet.getByRole("link", { name: "Add title manually" })).toHaveAttribute("href", "/add");
    await user.keyboard("{Escape}");
    expect(sheet).not.toBeInTheDocument();
    expect(more).toHaveFocus();

    await user.click(more);
    await user.click(within(screen.getByRole("dialog", { name: "More" })).getByRole("button", { name: "Display preferences" }));
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(screen.getByRole("dialog", { name: "Display preferences" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(more).toHaveFocus();

    const displayTrigger = header.getByRole("button", { name: "Display preferences" });
    await user.click(displayTrigger);
    expect(screen.getByRole("dialog", { name: "Display preferences" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(displayTrigger).toHaveFocus();

    await user.click(more);
    await user.click(within(screen.getByRole("dialog", { name: "More" })).getByRole("link", { name: "Account" }));
    expect(await screen.findByRole("heading", { name: "Account" })).toBeInTheDocument();
    expect(more).toHaveAttribute("aria-expanded", "false");
    expect(header.getByRole("link", { name: "Back to Home" })).toHaveAttribute("href", "/");
  });

  it("persists the desktop rail and replaces it with a single mobile nav when resized", async () => {
    const resize = matchDesktop(true);
    mockApi({ ...loggedIn, [search]: { body: page([]) } });
    const user = userEvent.setup();
    const view = renderApp("/");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const sidebar = screen.getByRole("complementary");
    expect(sidebar).toHaveClass("w-60");
    expect(within(nav).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "Home", "Library", "Activity", "Add", "Scan", "Places", "Settings", "Account",
    ]);
    expect(within(sidebar).getByRole("link", { name: "About data sources" })).toBeInTheDocument();
    expect(within(sidebar).getByRole("button", { name: "Sign out Ada" })).toBeInTheDocument();
    expect(document.querySelector("a")).toHaveAttribute("href", "#main");
    await user.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(sidebar).toHaveClass("w-[72px]");
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toHaveFocus();
    view.unmount();
    renderApp("/");
    expect(await screen.findByRole("complementary")).toHaveClass("w-[72px]");
    await user.click(screen.getByRole("button", { name: "Display preferences" }));
    act(() => resize(false));
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(document.querySelectorAll('nav[aria-label="Main"]')).toHaveLength(1);
    expect(screen.getByRole("dialog", { name: "Display preferences" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Display preferences" })).toHaveFocus();

    await user.click(screen.getByRole("button", { name: "More" }));
    act(() => resize(true));
    expect(screen.queryByRole("dialog", { name: "More" })).not.toBeInTheDocument();
    expect(document.querySelectorAll('nav[aria-label="Main"]')).toHaveLength(1);
  });
});
