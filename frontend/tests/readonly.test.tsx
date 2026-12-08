import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { adminUser, loggedIn, meBody, mockApi, renderApp } from "./helpers";
import { holdingView, identifierView, page, releaseDetail, workDetail, workSummary } from "./fixtures";

const editorMe = { ...meBody, user: { ...adminUser, role: "editor" as const }, effective_scopes: ["catalog:read", "catalog:write"] };
const viewerMe = { ...editorMe, user: { ...adminUser, role: "viewer" as const }, effective_scopes: ["catalog:read"] };

const base = { notes: null, revision: 1, created_at: "x", updated_at: "x", holding_count: 0, total_holding_count: 0, sort_order: 0, ui_url: "/" };
const loc = { ...base, id: "L1", name: "Office", parent_id: null, path: ["Office"], depth: 1, child_count: 0, ancestors: [], children: [] };
const prov = { ...base, id: "P1", label: "Home NAS", kind: "LOCAL_STORAGE", website_url: null };

function routes(me: { user: { role: string }; effective_scopes: string[] }) {
  return {
    ...loggedIn,
    "GET /api/v1/auth/me": { body: me },
    "GET /api/v1/search": { body: page([workSummary()]) },
    "GET /api/v1/locations/L1": { body: loc },
    "GET /api/v1/digital-providers/P1": { body: prov },
    "GET /api/v1/works/w1": { body: workDetail({ identifiers: [identifierView()] }) },
    "GET /api/v1/releases/r1": { body: releaseDetail({ identifiers: [identifierView()] }) },
    "GET /api/v1/holdings/h1": { body: holdingView() },
  };
}

const pages: { route: string; heading: string | RegExp; controls: (string | RegExp)[] }[] = [
  { route: "/locations/L1", heading: "Office", controls: ["Edit location", "New location name"] },
  { route: "/providers/P1", heading: "Home NAS", controls: ["Edit provider"] },
  { route: "/works/w1", heading: "The Lantern Keeper", controls: ["Edit work", /Add (an )?edition/, "Add another copy", /Add identifier/, /Remove identifier/, "Add photo"] },
  { route: "/releases/r1", heading: "Paperback", controls: ["Edit release", "Add another copy", /Add identifier/, /Remove identifier/, "Add photo"] },
  { route: "/holdings/h1", heading: /Physical|Owned|copy/i, controls: ["Edit copy", "Add photo"] },
];

describe("write controls follow catalog:write", () => {
  for (const p of pages) {
    it(`viewer sees no write controls on ${p.route}`, async () => {
      mockApi(routes(viewerMe));
      renderApp(p.route);
      expect(await screen.findByRole("heading", { level: 1, name: p.heading })).toBeInTheDocument();
      const checkWriteControls = () => {
        for (const c of p.controls) {
          expect(screen.queryByRole("button", { name: c })).not.toBeInTheDocument();
          expect(screen.queryByRole("link", { name: c })).not.toBeInTheDocument();
          expect(screen.queryByLabelText(c)).not.toBeInTheDocument();
        }
        expect(screen.queryByRole("link", { name: /Edit release/ })).not.toBeInTheDocument();
      };
      checkWriteControls();
      for (const name of [/^Editions/, /^Metadata & IDs/, /^Photos/]) {
        const tab = screen.queryByRole("tab", { name });
        if (!tab) continue;
        await userEvent.click(tab);
        checkWriteControls();
      }
    });
    it(`editor still sees write controls on ${p.route}`, async () => {
      mockApi(routes(editorMe));
      renderApp(p.route);
      expect(await screen.findByRole("heading", { level: 1, name: p.heading })).toBeInTheDocument();
      const first = p.controls[0]!;
      expect(screen.queryByRole("button", { name: first }) ?? screen.queryByLabelText(first) ?? screen.queryByRole("link", { name: first })).not.toBeNull();
    });
  }

  it("viewer is redirected away from /add and has no Add nav", async () => {
    mockApi(routes(viewerMe));
    renderApp("/add");
    expect(await screen.findByRole("searchbox", { name: "Search the library" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /^Add$/ })).not.toBeInTheDocument();
  });

  it("editor reaches /add", async () => {
    mockApi(routes(editorMe));
    renderApp("/add");
    expect(await screen.findByRole("heading", { name: "Add a title" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /^Add$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("searchbox", { name: "Search the library" })).not.toBeInTheDocument();
  });
});

describe("library filters round-trip", () => {
  it("year and missing params reach the search call", async () => {
    const api = mockApi(routes(editorMe));
    renderApp("/library?year_from=1990&year_to=2000&missing=identifiers");
    await screen.findByText("1 work");
    const q = api.callsTo("GET /api/v1/search")[0]!.query.toString();
    expect(q).toContain("year_from=1990");
    expect(q).toContain("year_to=2000");
    expect(q).toContain("missing=identifiers");
    await userEvent.click(screen.getByRole("button", { name: /^Filters/ }));
    expect(screen.getByLabelText("Year from")).toHaveValue("1990");
    expect(screen.getByLabelText("Identifiers")).toBeChecked();
  });
});
