import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { adminUser, loggedIn, meBody, mockApi, openMore, renderApp } from "./helpers";
import { page, workSummary } from "./fixtures";

const search = { "GET /api/v1/search": { body: page([workSummary()]) } };

const editorMe = {
  ...meBody,
  user: { ...adminUser, role: "editor" as const },
  effective_scopes: ["catalog:read", "catalog:write"],
};
const viewerMe = { ...editorMe, user: { ...adminUser, role: "viewer" as const }, effective_scopes: ["catalog:read"] };

describe("places access", () => {
  it("shows Places (not Settings) to an editor with catalog:write", async () => {
    mockApi({ ...loggedIn, ...search, "GET /api/v1/auth/me": { body: editorMe } });
    renderApp("/library");
    await openMore(userEvent.setup());
    expect(await screen.findByRole("link", { name: /Places/ })).toHaveAttribute("href", "/places");
    expect(screen.queryByRole("link", { name: /Settings/ })).not.toBeInTheDocument();
  });

  it("hides Places from a read-only viewer and redirects /places to the library", async () => {
    mockApi({ ...loggedIn, ...search, "GET /api/v1/auth/me": { body: viewerMe } });
    renderApp("/places");
    expect(await screen.findByRole("link", { name: /The Lantern Keeper/ })).toBeInTheDocument();
    await openMore(userEvent.setup());
    expect(screen.getByRole("link", { name: "Account" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Places/ })).not.toBeInTheDocument();
  });
});

describe("Places categories", () => {
  it.each([
    { tab: "locations", title: "Locations", label: "Add location", form: "Add location" },
    { tab: "providers", title: "Digital providers", label: "Add provider", form: "Add provider" },
    { tab: "formats", title: "Formats", label: "Add format", form: "Add custom format" },
  ])("opens and collapses the create form in $title", async ({ tab, title, label, form }) => {
    mockApi(loggedIn);
    const user = userEvent.setup();
    renderApp(`/places?tab=${tab}`);
    expect(await screen.findByRole("tab", { name: title, selected: true })).toBeVisible();
    const add = screen.getByRole("button", { name: `+ ${label}`, expanded: false });
    expect(screen.queryByRole("form", { name: form })).not.toBeInTheDocument();
    await user.click(add);
    expect(add).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("form", { name: form })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Hide form", expanded: true }));
    expect(add).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("form", { name: form })).not.toBeInTheDocument();
  });
});

describe("add flow series", () => {
  it("sends a series membership with the new work", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": {
        status: 201,
        body: {
          work: { id: "w1", type: "BOOK", title: "Dune", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w1" },
          additional_works: [],
          release: { id: "r1", label: "Dune", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r1" },
          holding: null,
          created: { work: true, release: true, holding: false, additional_works: [] },
          warnings: [],
        },
      },
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: /^Edition & series details/ }));
    await user.click(screen.getByRole("button", { name: /Add series/ }));
    await user.type(screen.getByLabelText("Series 1 name"), "Dune Chronicles");
    await user.type(screen.getByLabelText("Series 1 label"), "Book 1");
    await user.type(screen.getByLabelText("Series 1 position"), "1");
    await user.click(screen.getByLabelText("I own a copy of this"));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as { work: { series: unknown[] } };
    expect(body.work.series).toEqual([{ name: "Dune Chronicles", kind: "BOOK_SERIES", label: "Book 1", sort_index: 1 }]);
  });
});
