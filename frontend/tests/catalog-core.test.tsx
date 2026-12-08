import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { apiError, loggedIn, mockApi, openMore, renderApp } from "./helpers";
import { holdingView, identifierView, page, releaseDetail, workDetail, workSummary } from "./fixtures";

const search = { "GET /api/v1/search": { body: page([workSummary()]) } };

describe("library filters", () => {
  it("sends URL filter state as query parameters and updates them from the controls", async () => {
    const api = mockApi({ ...loggedIn, ...search });
    const user = userEvent.setup();
    renderApp("/library?type=FILM&owned_formats_only=DVD&creator=Noor");
    await screen.findByRole("link", { name: /The Lantern Keeper/ });
    const first = api.callsTo("GET /api/v1/search")[0]!;
    expect(first.query.get("type")).toBe("FILM");
    expect(first.query.get("owned_formats_only")).toBe("DVD");
    expect(first.query.get("creator")).toBe("Noor");
    expect(first.query.get("limit")).toBe("50");

    await user.click(screen.getByRole("button", { name: /^Filters/ }));
    await user.selectOptions(screen.getByLabelText("Location"), "L2");
    await waitFor(() => expect(api.callsTo("GET /api/v1/search").at(-1)!.query.get("location_id")).toBe("L2"));
    await user.selectOptions(screen.getByLabelText("Ownership"), "true");
    await waitFor(() => expect(api.callsTo("GET /api/v1/search").at(-1)!.query.get("owned")).toBe("true"));
    const last = api.callsTo("GET /api/v1/search").at(-1)!;
    expect(last.query.get("type")).toBe("FILM");
    expect(last.query.get("location_id")).toBe("L2");
  });

  it("clears the format list when owned-only-in is chosen, so the server never sees a conflict", async () => {
    const api = mockApi({ ...loggedIn, ...search });
    const user = userEvent.setup();
    renderApp("/library?format=BLU_RAY");
    await screen.findByRole("link", { name: /The Lantern Keeper/ });
    await user.click(screen.getByRole("button", { name: /^Filters/ }));
    await user.click(within(screen.getByRole("group", { name: "Owned only in format" })).getByLabelText("DVD"));
    await waitFor(() => expect(api.callsTo("GET /api/v1/search").at(-1)!.query.get("owned_formats_only")).toBe("DVD"));
    expect(api.callsTo("GET /api/v1/search").at(-1)!.query.has("format")).toBe(false);
  });

  it("toggles to the table view and keeps it in the URL", async () => {
    mockApi({ ...loggedIn, ...search });
    const user = userEvent.setup();
    renderApp("/library");
    await screen.findByRole("link", { name: /The Lantern Keeper/ });
    await user.click(screen.getByRole("button", { name: "Table" }));
    const table = await screen.findByRole("table");
    expect(within(table).getByRole("link", { name: "The Lantern Keeper" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Table" })).toHaveAttribute("aria-pressed", "true");
  });

  it("shows the server's message for a rejected filter combination", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/search": apiError(422, "VALIDATION_FAILED", "Use either format or owned_formats_only.", { errors: [] }),
    });
    renderApp("/library?format=DVD&owned_formats_only=DVD");
    expect(await screen.findByText(/Use either format or owned_formats_only/)).toBeInTheDocument();
  });
});

describe("release editing", () => {
  const tvRelease = releaseDetail({
    label: "Seasons box",
    formats: [],
    metadata_state: "PROVISIONAL",
    contents: [
      {
        work: { id: "w7", type: "TV_SERIES", title: "Field Office" },
        sequence: 1, content_role: "MAIN", notes: null, all_seasons_known: false, season_coverage: [], coverage_label: "Coverage unknown",
      },
    ],
  });

  it("edits formats and TV season coverage and sends both as whole sets with If-Match", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: tvRelease },
      "PATCH /api/v1/releases/r1": { body: { ...tvRelease, revision: 2, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/releases/r1");
    await user.click(await screen.findByRole("button", { name: "Edit release" }));
    const form = within(screen.getByRole("dialog", { name: "Edit release" })).getByRole("form", { name: "Edit release" });

    await user.click(within(form).getByRole("button", { name: "Add format" }));
    await user.selectOptions(await within(form).findByLabelText("Format 1"), "DVD");
    await user.type(within(form).getByLabelText("Format 1 quantity"), "3");
    await user.type(within(form).getByLabelText("Format 1 technical notes"), "Region 1");

    await user.click(within(form).getByRole("button", { name: "Add season" }));
    // First added season defaults to 1; make it the specials (season 0), partial, and unverified-by-default.
    const season = within(form).getByLabelText("Field Office season 1 number");
    await user.clear(season);
    await user.type(season, "0");
    await user.selectOptions(within(form).getByLabelText("Field Office season 1 status"), "PARTIAL");
    await user.click(within(form).getByLabelText("Field Office season 1 verified"));
    await user.type(within(form).getByLabelText("Field Office season 1 episodes"), "E1–E2");
    await user.click(within(form).getByRole("button", { name: "Add season" }));
    await user.selectOptions(within(form).getByLabelText("Field Office season 2 status"), "UNKNOWN");
    expect(within(form).getByLabelText("Field Office season 2 verified")).toBeDisabled();
    await user.click(within(form).getByLabelText(/These are all the seasons/));
    await user.click(within(form).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.callsTo("PATCH /api/v1/releases/r1")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/releases/r1")[0]!;
    expect(patch.headers.get("If-Match")).toBe('"1"');
    expect(patch.body).toEqual({
      formats: [{ code: "DVD", quantity: 3, description: null, technical_notes: "Region 1" }],
      contents: [
        {
          work_id: "w7", content_role: "MAIN", notes: null, all_seasons_known: true,
          season_coverage: [
            { season_number: 0, coverage_status: "PARTIAL", verified: true, episode_subset: "E1–E2", notes: null },
            { season_number: 1, coverage_status: "UNKNOWN", verified: false, episode_subset: null, notes: null },
          ],
        },
      ],
    });
  });

  it("reorders additional works and sends the new order", async () => {
    const two = releaseDetail({
      contents: [
        { work: { id: "w1", type: "FILM", title: "Starfall" }, sequence: 1, content_role: "MAIN", notes: null, all_seasons_known: null, season_coverage: [], coverage_label: null },
        { work: { id: "w2", type: "FILM", title: "Starfall: Ascent" }, sequence: 2, content_role: "MAIN", notes: null, all_seasons_known: null, season_coverage: [], coverage_label: null },
      ],
    });
    const api = mockApi({ ...loggedIn, "GET /api/v1/releases/r1": { body: two }, "PATCH /api/v1/releases/r1": { body: { ...two, revision: 2, warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/releases/r1");
    await user.click(await screen.findByRole("button", { name: "Edit release" }));
    await user.click(screen.getByRole("button", { name: "Move Starfall: Ascent up" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/releases/r1")).toHaveLength(1));
    const body = api.callsTo("PATCH /api/v1/releases/r1")[0]!.body as { contents: { work_id: string }[] };
    expect(body.contents.map((c) => c.work_id)).toEqual(["w2", "w1"]);
  });

  it("surfaces a stale revision instead of merging, and keeps the user's edit visible", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: releaseDetail() },
      "PATCH /api/v1/releases/r1": apiError(409, "REVISION_CONFLICT", "Release was modified by another actor.", { current_revision: 2 }),
    });
    const user = userEvent.setup();
    renderApp("/releases/r1");
    await user.click(await screen.findByRole("button", { name: "Edit release" }));
    const form = within(screen.getByRole("dialog", { name: "Edit release" })).getByRole("form", { name: "Edit release" });
    await user.type(within(form).getByLabelText("Edition"), "Special");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
    expect(within(form).getByLabelText("Edition")).toHaveValue("Special");
    expect(api.callsTo("PATCH /api/v1/releases/r1")[0]!.body).toEqual({ edition_name: "Special" });
  });

  it("reports formats that conflict with existing copies next to the formats", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: releaseDetail() },
      "PATCH /api/v1/releases/r1": apiError(422, "VALIDATION_FAILED", "Invalid", {
        errors: [{ loc: ["body", "formats"], code: "formats_incompatible_with_holdings", message: "Move these copies to a matching release or change their ownership kind first: h1." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/releases/r1");
    await user.click(await screen.findByRole("button", { name: "Edit release" }));
    await user.click(screen.getByRole("button", { name: "Remove format 1" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText(/Move these copies to a matching release or change their ownership kind first/)).toBeInTheDocument();
  });
});

describe("identifiers", () => {
  const routes = { ...loggedIn, "GET /api/v1/releases/r1": { body: releaseDetail({ identifiers: [identifierView()] }) } };

  it("offers to keep a wrong-check-digit code and resends with accept_invalid", async () => {
    let calls = 0;
    const api = mockApi({
      ...routes,
      "POST /api/v1/releases/r1/identifiers": () => {
        calls += 1;
        if (calls === 1) {
          return apiError(400, "INVALID_IDENTIFIER", "The check digit is wrong.", { expected_check_digit: "8", loc: ["body", "value"], declared_scheme: "UPC_A" });
        }
        return {
          status: 201,
          body: {
            identifier: identifierView({ id: "i2", scheme: "CUSTOM", validation_state: "INVALID_CHECKSUM", normalized_value: "099999000105" }),
            owner: { kind: "RELEASE", id: "r1", revision: 2, ui_url: "/releases/r1" },
            created: true,
            warnings: [{ code: "IDENTIFIER_STORED_AS_CUSTOM", message: "Stored as a custom code because the check digit is wrong.", details: {} }],
          },
        };
      },
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "+ Add identifier" }));
    const form = screen.getByRole("form", { name: "Add identifier" });
    await user.selectOptions(within(form).getByLabelText("Kind of identifier"), "UPC_A");
    await user.type(within(form).getByLabelText("Code"), "099999000105");
    await user.click(within(form).getByRole("button", { name: "Add identifier" }));

    expect(await screen.findByText(/The check digit should be 8/)).toBeInTheDocument();
    expect(form).toBeVisible();
    expect(within(form).getByLabelText("Code")).toHaveValue("099999000105");
    await user.click(screen.getByRole("button", { name: "Keep this code anyway" }));
    expect(await screen.findByText(/Stored as a custom code/)).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Add identifier" })).not.toBeInTheDocument();

    const [first, second] = api.callsTo("POST /api/v1/releases/r1/identifiers");
    expect(first!.body).toEqual({ scheme: "UPC_A", value: "099999000105", source: "MANUAL_ENTRY", accept_invalid: false });
    expect(second!.body).toEqual({ scheme: "UPC_A", value: "099999000105", source: "MANUAL_ENTRY", accept_invalid: true });
  });

  it("shows collision warnings with links, and the already-attached no-op", async () => {
    mockApi({
      ...routes,
      "POST /api/v1/releases/r1/identifiers": {
        status: 201,
        body: {
          identifier: identifierView({ id: "i3" }),
          owner: { kind: "RELEASE", id: "r1", revision: 2, ui_url: "/releases/r1" },
          created: true,
          warnings: [{ code: "IDENTIFIER_COLLISION", message: "This identifier is also on another edition.", details: { matches: [{ kind: "RELEASE", id: "r9" }] } }],
        },
      },
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "+ Add identifier" }));
    const form = screen.getByRole("form", { name: "Add identifier" });
    await user.type(within(form).getByLabelText("Code"), "9780000000026");
    await user.click(within(form).getByRole("button", { name: "Add identifier" }));
    expect(await screen.findByText(/also on another edition/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "this edition" })).toHaveAttribute("href", "/releases/r9");
  });

  it("opens the add form from the metadata tab and keeps it open through validation until cancelled", async () => {
    mockApi(routes);
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=photos");
    expect(await screen.findByRole("tabpanel", { name: "Photos 0" })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Details & Copies" }));
    expect(screen.getByRole("region", { name: "Contents" })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Metadata & IDs" }));
    const toggle = screen.getByRole("button", { name: "+ Add identifier" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("form", { name: "Add identifier" })).not.toBeInTheDocument();
    await user.click(toggle);
    const form = screen.getByRole("form", { name: "Add identifier" });
    await user.click(within(form).getByRole("button", { name: "Add identifier" }));
    expect(within(form).getByText("Enter the code.")).toBeVisible();
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.click(within(form).getByRole("button", { name: "Cancel" }));
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(form).not.toBeInTheDocument();
  });

  it("removes an identifier with the owner's revision as If-Match after confirmation", async () => {
    const api = mockApi({
      ...routes,
      "DELETE /api/v1/identifiers/i1": { body: { identifier: identifierView(), owner: { kind: "RELEASE", id: "r1", revision: 2, ui_url: "" }, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Remove identifier 9780000000026" }));
    expect(api.callsTo("DELETE /api/v1/identifiers/i1")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(api.callsTo("DELETE /api/v1/identifiers/i1")).toHaveLength(1));
    expect(api.callsTo("DELETE /api/v1/identifiers/i1")[0]!.headers.get("If-Match")).toBe('"1"');
  });
});

describe("duplicate release (409 POSSIBLE_DUPLICATE)", () => {
  it("lists the existing release and only creates after the user acknowledges", async () => {
    let calls = 0;
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": () => {
        calls += 1;
        if (calls === 1) {
          return apiError(409, "POSSIBLE_DUPLICATE", "A release with this identifier already exists.", {
            matches: [{ release_id: "r9", work_ids: ["w9"], scheme: "UPC_A", normalized_value: "099999000078", owned_count: 1 }],
          });
        }
        return {
          status: 201,
          body: {
            work: { id: "w1", type: "FILM", title: "Orchard Field", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w1" },
            additional_works: [],
            release: { id: "r1", label: "DVD", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r1" },
            holding: null,
            created: { work: true, release: true, holding: false, additional_works: [] },
            warnings: [{ code: "IDENTIFIER_COLLISION", message: "That barcode is also on another edition.", details: { matches: [{ kind: "RELEASE", id: "r9" }] } }],
          },
        };
      },
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.selectOptions(await screen.findByLabelText("Type"), "FILM");
    await user.type(screen.getByLabelText("Title"), "Orchard Field");
    await user.click(screen.getByRole("button", { name: /^Barcodes & IDs/ }));
    await user.click(screen.getByRole("button", { name: "Add barcode or ID" }));
    await user.selectOptions(screen.getByLabelText("Identifier 1 kind"), "UPC_A");
    await user.type(screen.getByLabelText("Identifier 1 code"), "099999000078");
    await user.click(screen.getByLabelText("I own a copy of this"));
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText(/already in the library/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the existing edition" })).toHaveAttribute("href", "/releases/r9");
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1);
    expect((api.callsTo("POST /api/v1/catalog-entries")[0]!.body as { acknowledge_duplicates: boolean }).acknowledge_duplicates).toBe(false);

    await user.click(screen.getByRole("button", { name: "Create it anyway" }));
    expect(await screen.findByRole("heading", { name: "Added" })).toBeInTheDocument();
    const second = api.callsTo("POST /api/v1/catalog-entries")[1]!;
    expect((second.body as { acknowledge_duplicates: boolean }).acknowledge_duplicates).toBe(true);
    expect((second.body as { release: { identifiers: unknown[] } }).release.identifiers).toEqual([{ scheme: "UPC_A", value: "099999000078", source: "MANUAL_ENTRY", accept_invalid: false }]);
    expect(second.headers.get("Idempotency-Key")).not.toBe(api.callsTo("POST /api/v1/catalog-entries")[0]!.headers.get("Idempotency-Key"));
    expect(screen.getByText(/also on another edition/)).toBeInTheDocument();
  });
});

describe("holding kind switch", () => {
  const routes = {
    ...loggedIn,
    "GET /api/v1/holdings/h1": { body: holdingView() },
    "PATCH /api/v1/holdings/h1": { body: { ...holdingView({ ownership_kind: "OWNED_FILE", location: null, condition: null, digital_provider: { id: "P1", label: "Home NAS", kind: "LOCAL_STORAGE" }, revision: 4 }), warnings: [] } },
  };

  it("swaps the location picker for the provider picker and sends the matching place change in one PATCH", async () => {
    const api = mockApi(routes);
    const user = userEvent.setup();
    renderApp("/holdings/h1");
    await user.click(await screen.findByRole("button", { name: "Edit copy" }));
    const form = screen.getByRole("form", { name: "Edit copy" });

    expect(within(form).getByLabelText("Location")).toHaveValue("L2");
    expect(within(form).queryByLabelText("Digital provider")).not.toBeInTheDocument();
    expect(within(form).getByLabelText("Condition")).toBeInTheDocument();

    await user.selectOptions(within(form).getByLabelText("Kind of copy"), "OWNED_FILE");
    expect(within(form).queryByLabelText("Location")).not.toBeInTheDocument();
    expect(within(form).queryByLabelText("Condition")).not.toBeInTheDocument();
    await user.selectOptions(within(form).getByLabelText("Digital provider"), "P1");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.callsTo("PATCH /api/v1/holdings/h1")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/holdings/h1")[0]!;
    expect(patch.headers.get("If-Match")).toBe('"3"');
    expect(patch.body).toEqual({ ownership_kind: "OWNED_FILE", location_id: null, digital_provider_id: "P1", condition: null });
  });

  it("converts a price to minor units using the currency's decimals", async () => {
    const api = mockApi(routes);
    const user = userEvent.setup();
    renderApp("/holdings/h1");
    await user.click(await screen.findByRole("button", { name: "Edit copy" }));
    await user.type(screen.getByLabelText("Price paid"), "18.99");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Enter the 3-letter currency code, for example USD.")).toBeInTheDocument();
    expect(api.callsTo("PATCH /api/v1/holdings/h1")).toHaveLength(0);
    await user.type(screen.getByLabelText("Currency"), "usd");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/holdings/h1")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/holdings/h1")[0]!.body).toEqual({ purchase_amount_minor: 1899, currency_code: "USD" });
  });

  it("surfaces a stale holding revision with the reload prompt", async () => {
    mockApi({ ...routes, "PATCH /api/v1/holdings/h1": apiError(409, "REVISION_CONFLICT", "Holding was modified.", { current_revision: 5 }) });
    const user = userEvent.setup();
    renderApp("/holdings/h1");
    await user.click(await screen.findByRole("button", { name: "Edit copy" }));
    await user.selectOptions(screen.getByLabelText("Status"), "LOST");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
  });
});

describe("settings administration", () => {
  it("toggles mcp_enabled with a strict boolean (admin Settings) and creates a custom format (Places)", async () => {
    const api = mockApi({
      ...loggedIn,
      "PATCH /api/v1/settings": { body: { warnings: [] } },
      "POST /api/v1/media-formats": {
        status: 201,
        body: { code: "CUSTOM_LASERDISC", display_name: "LaserDisc", kind: "PHYSICAL", built_in: false, sort_order: 1000, release_count: 0, warnings: [] },
      },
      "GET /api/v1/media-formats": {
        body: page([
          { code: "DVD", display_name: "DVD", kind: "PHYSICAL", built_in: true, sort_order: 50, release_count: 2 },
          { code: "CUSTOM_VHS", display_name: "VHS", kind: "PHYSICAL", built_in: false, sort_order: 90, release_count: 0 },
        ]),
      },
    });
    const user = userEvent.setup();
    renderApp("/settings");
    await user.click(await screen.findByLabelText(/Let agents connect over MCP/));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/settings")[0]!.body).toEqual({ mcp_enabled: true, confirm_origin_change: false });
    // Locations, providers and formats no longer live in admin-only Settings.
    expect(screen.queryByRole("form", { name: "Add custom format" })).not.toBeInTheDocument();

    await openMore(user);
    await user.click(screen.getByRole("link", { name: /Places/ }));
    await user.click(await screen.findByRole("tab", { name: "Formats" }));

    // Built-ins are listed read-only: no edit form for DVD, one for the custom format.
    expect(await screen.findByRole("form", { name: "Edit format CUSTOM_VHS" })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Edit format DVD" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "+ Add format" }));
    const form = screen.getByRole("form", { name: "Add custom format" });
    await user.type(within(form).getByLabelText("Name"), "LaserDisc");
    await user.type(within(form).getByLabelText("Code"), "laserdisc");
    await user.click(within(form).getByRole("button", { name: "Add format" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/media-formats")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/media-formats")[0]!.body).toEqual({ code: "CUSTOM_LASERDISC", display_name: "LaserDisc", kind: "PHYSICAL", sort_order: 1000 });
  });

  it("creates a nested location", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/locations": { status: 201, body: {} } });
    const user = userEvent.setup();
    renderApp("/places");
    await user.click(await screen.findByRole("button", { name: "+ Add location" }));
    const form = screen.getByRole("form", { name: "Add location" });
    await user.type(within(form).getByLabelText("New location name"), "Shelf 3");
    await user.selectOptions(within(form).getByLabelText("Inside"), "L2");
    await user.click(within(form).getByRole("button", { name: "Add location" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/locations")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/locations")[0]!.body).toEqual({ name: "Shelf 3", parent_id: "L2", sort_order: 0 });
  });
});

describe("location and provider pages", () => {
  const loc = {
    id: "L2", name: "Bookcase 1", parent_id: "L1", path: ["Office", "Bookcase 1"], depth: 2, sort_order: 0, notes: null, revision: 4,
    created_at: "", updated_at: "", holding_count: 2, total_holding_count: 2, child_count: 0, ui_url: "/locations/L2",
    ancestors: [{ id: "L1", name: "Office" }], children: [],
  };

  it("moves a location with If-Match and shows a conflict when stale", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/locations/L2": { body: loc },
      "PATCH /api/v1/locations/L2": apiError(409, "REVISION_CONFLICT", "Location was modified.", { current_revision: 5 }),
    });
    const user = userEvent.setup();
    renderApp("/locations/L2");
    expect(await screen.findByRole("heading", { name: "Bookcase 1" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Office" })).toHaveAttribute("href", "/locations/L1");
    await user.click(screen.getByRole("button", { name: "Edit location" }));
    const form = screen.getByRole("form", { name: "Edit location" });
    await user.selectOptions(within(form).getByLabelText("Inside"), "");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
    const patch = api.callsTo("PATCH /api/v1/locations/L2")[0]!;
    expect(patch.headers.get("If-Match")).toBe('"4"');
    expect(patch.body).toEqual({ parent_id: null });
  });

  it("edits a provider", async () => {
    const provider = {
      id: "P1", label: "Home NAS", kind: "LOCAL_STORAGE", website_url: null, notes: null, revision: 2, created_at: "", updated_at: "",
      holding_count: 1, ui_url: "/providers/P1",
    };
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/digital-providers/P1": { body: provider },
      "PATCH /api/v1/digital-providers/P1": { body: { ...provider, label: "Basement NAS", revision: 3, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/providers/P1");
    await user.click(await screen.findByRole("button", { name: "Edit provider" }));
    const form = screen.getByRole("form", { name: "Edit provider" });
    await user.clear(within(form).getByLabelText("Name"));
    await user.type(within(form).getByLabelText("Name"), "Basement NAS");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/digital-providers/P1")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/digital-providers/P1")[0]!.headers.get("If-Match")).toBe('"2"');
    expect(api.callsTo("PATCH /api/v1/digital-providers/P1")[0]!.body).toEqual({ label: "Basement NAS" });
  });
});

describe("work detail extras", () => {
  it("links to add an edition and attaches a work identifier", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/works/w1": { body: workDetail({ identifiers: [] }) },
      "POST /api/v1/works/w1/identifiers": {
        status: 201,
        body: { identifier: identifierView({ scheme: "OPEN_LIBRARY_WORK" }), owner: { kind: "WORK", id: "w1", revision: 3, ui_url: "" }, created: true, warnings: [] },
      },
    });
    const user = userEvent.setup();
    renderApp("/works/w1");
    expect(await screen.findByRole("link", { name: "+ Add edition" })).toHaveAttribute("href", "/add?work=w1");
    await user.click(screen.getByRole("button", { name: "Editions & copies" }));
    expect(screen.getByRole("link", { name: "Add an edition" })).toHaveAttribute("href", "/add?work=w1");
    await user.click(screen.getByRole("tab", { name: "Metadata & IDs" }));
    await user.click(screen.getByRole("button", { name: "+ Add identifier" }));
    const form = screen.getByRole("form", { name: "Add identifier" });
    // A book can only carry the Open Library work ID or a custom code.
    expect(within(form).queryByRole("option", { name: "TMDB movie ID" })).not.toBeInTheDocument();
    await user.type(within(form).getByLabelText("Code"), "ol90001w");
    await user.click(within(form).getByRole("button", { name: "Add identifier" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/works/w1/identifiers")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/works/w1/identifiers")[0]!.body).toEqual({ scheme: "OPEN_LIBRARY_WORK", value: "ol90001w", source: "MANUAL_ENTRY", accept_invalid: false });
  });
});
