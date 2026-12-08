import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetSessionForTests } from "@/features/scan/session";
import { apiError, loggedIn, mockApi, renderApp, type MockReply } from "./helpers";
import { candidateView, suggestedField } from "./fixtures-metadata";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

const input = { raw: "x", symbology: null, addon: null, media_hint: null, scheme: null };
const classification = { input_scheme: "EAN_13", scheme: "ISBN_13", normalized_value: "x", validation_state: "VALID", isbn_10: null };

const resolved = (candidates: unknown[]): MockReply => ({
  body: { input, classification, normalized_identifiers: [], match_status: "CANDIDATES", matches: [], candidates, needs_review: true, warnings: [] },
});

const committed: MockReply = {
  status: 201,
  body: {
    work: { id: "w9", type: "BOOK", title: "The Lantern Keeper", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w9" },
    additional_works: [],
    release: { id: "r9", label: "Paperback", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r9" },
    holding: { id: "h9", ownership_kind: "PHYSICAL", status: "OWNED", revision: 1, ui_url: "/holdings/h9" },
    identifier: {},
    created: { work: true, release: true, holding: true, additional_works: [], identifier: true },
    warnings: [],
  },
};

/** An ISBN hit: the provider confirmed the code, so it describes this edition. */
const isbnHit = () =>
  candidateView({
    id: "cb1",
    candidate_kind: "WORK_AND_RELEASE",
    matched_work_id: null,
    lookup: { scheme: "ISBN_13", value: "9780000000019" },
    confidence_category: "EXACT_IDENTIFIER",
    suggested: {
      "work.title": suggestedField("The Lantern Keeper", "EXACT_IDENTIFIER"),
      "work.creators": suggestedField([{ name: "Mira Example", role: "AUTHOR" }], "EXACT_IDENTIFIER"),
      "work.original_year": suggestedField(1993, "EXACT_IDENTIFIER"),
      "release.publisher_or_studio": suggestedField("Harbor House", "EXACT_IDENTIFIER"),
      "release.identifiers": suggestedField([{ scheme: "ISBN_13", value: "9780000000019" }], "EXACT_IDENTIFIER"),
    },
  });

/** A disc UPC hit from TMDB: only the Work is known. */
const discHit = () =>
  candidateView({
    id: "cd1",
    provider: "tmdb",
    candidate_kind: "WORK",
    matched_work_id: null,
    confidence_category: "PROBABLE_WORK",
    provenance: { ...candidateView().provenance, provider: "tmdb", attribution: "Data from TMDB" },
    suggested: {
      "work.title": suggestedField("Harbor Lights"),
      "work.original_year": suggestedField(1999),
      "release.publisher_or_studio": suggestedField("Some Studio"),
      "release.region_code": suggestedField("A"),
    },
  });

async function enter(user: ReturnType<typeof userEvent.setup>, code: string) {
  const box = await screen.findByLabelText("Enter code");
  await user.clear(box);
  await user.type(box, code);
  await user.click(screen.getByRole("button", { name: "Look up" }));
}

beforeEach(() => {
  vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
  resetSessionForTests();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("scan intake with provider candidates", () => {
  it("an ISBN hit shows edition-level confidence and commits candidate_id + confirmed_fields", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved([isbnHit()]), "POST /api/v1/intake/commit": committed });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000019");
    const row = await screen.findByTestId("suggestion");
    expect(within(row).getByText("Matched by code")).toBeInTheDocument();
    expect(within(row).getByTestId("edition-level")).toHaveTextContent("Edition-level match");
    expect(within(row).getByTestId("attribution")).toHaveTextContent("Open Library");
    await user.click(within(row).getByRole("button", { name: "Use this suggestion" }));

    const form = await screen.findByRole("form", { name: "Confirm add" });
    expect(within(form).getByLabelText("Title")).toHaveValue("The Lantern Keeper");
    expect(within(form).getByLabelText("Publisher or studio")).toHaveValue("Harbor House");
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/intake/commit")[0]!.body as Record<string, unknown>;
    expect(body["candidate_id"]).toBe("cb1");
    expect([...(body["confirmed_fields"] as string[])].sort()).toEqual(
      ["release.identifiers", "release.publisher_or_studio", "work.creators", "work.original_year", "work.title"].sort(),
    );
    expect(body["scan"]).toMatchObject({ raw_code: "9780000000019" });
    expect(api.callsTo("POST /api/v1/intake/commit")[0]!.headers.get("Idempotency-Key")).toBeTruthy();
    expect(await screen.findByTestId("added-count")).toHaveTextContent("1");
  });

  it("an edited field is the user's own value: it leaves confirmed_fields and is sent as a plain field", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved([isbnHit()]), "POST /api/v1/intake/commit": committed });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000019");
    await user.click(await screen.findByRole("button", { name: "Use this suggestion" }));
    const form = await screen.findByRole("form", { name: "Confirm add" });
    const title = within(form).getByLabelText("Title");
    await user.clear(title);
    await user.type(title, "The Lantern Keeper (2nd ed.)");
    await user.clear(within(form).getByLabelText("Publisher or studio"));
    await user.type(within(form).getByLabelText("Publisher or studio"), "Dock Press");
    await user.click(within(form).getByRole("checkbox", { name: "Use creators from provider" }));
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/intake/commit")[0]!.body as { work: Record<string, unknown>; release: Record<string, unknown>; confirmed_fields: string[] };
    expect(body.work["title"]).toBe("The Lantern Keeper (2nd ed.)");
    expect(body.release["publisher_or_studio"]).toBe("Dock Press");
    expect(body.confirmed_fields).not.toContain("work.title");
    expect(body.confirmed_fields).not.toContain("release.publisher_or_studio");
    expect(body.confirmed_fields).not.toContain("work.creators");
    expect(body.confirmed_fields).toContain("work.original_year");
  });

  it("a disc/TMDB Work-level hit says the edition is unconfirmed, offers no release fields and requires a format", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved([discHit()]), "POST /api/v1/intake/commit": committed });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "0099999000016");
    const row = await screen.findByTestId("suggestion");
    expect(within(row).getByTestId("work-level-warning")).toHaveTextContent(/exact edition, format and region are unconfirmed/);
    expect(within(row).getByTestId("attribution")).toHaveTextContent("not endorsed or certified by TMDB");
    await user.click(within(row).getByRole("button", { name: "Use this suggestion" }));

    const form = await screen.findByRole("form", { name: "Confirm add" });
    expect(within(form).getByTestId("work-level-warning")).toHaveTextContent(/unconfirmed/);
    // No release claim is pre-filled from a Work-level candidate.
    expect(within(form).queryByLabelText("Publisher or studio")).not.toBeInTheDocument();
    expect(within(form).queryByLabelText("Region")).not.toBeInTheDocument();
    expect(within(form).getByLabelText("Title")).toHaveValue("Harbor Lights");

    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    expect(await within(form).findByText(/only identified the title/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(0);

    await user.click(within(form).getByRole("button", { name: "Add format" }));
    await user.selectOptions(await within(form).findByLabelText("Format 1"), "DVD");
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/intake/commit")[0]!.body as { release: Record<string, unknown>; confirmed_fields: string[]; candidate_id: string };
    expect(body.candidate_id).toBe("cd1");
    expect(body.confirmed_fields.every((f) => f.startsWith("work."))).toBe(true);
    expect(body.release["publisher_or_studio"]).toBeUndefined();
    expect(body.release["region_code"]).toBeUndefined();
    expect(body.release["formats"]).toEqual([expect.objectContaining({ code: "DVD" })]);
  });

  it("keeps the session and idempotency key when the response is lost: Save for later stores the candidate body", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved([isbnHit()]) });
    api.set("POST /api/v1/intake/commit", () => {
      throw new TypeError("network down");
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000019");
    await user.click(await screen.findByRole("button", { name: "Use this suggestion" }));
    const form = await screen.findByRole("form", { name: "Confirm add" });
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await user.click(await screen.findByRole("button", { name: "Save for later" }));
    const stored = Object.entries(sessionStorage).find(([k]) => k.startsWith("slipcase.scan.session.v1"));
    expect(stored).toBeTruthy();
    const items = (JSON.parse(stored![1]) as { items: { outcome: string; retry: { body: { candidate_id: string; confirmed_fields: string[] }; key: string } }[] }).items;
    expect(items[0]!.outcome).toBe("pending");
    expect(items[0]!.retry.body.candidate_id).toBe("cb1");
    expect(items[0]!.retry.body.confirmed_fields).toContain("work.title");
    expect(items[0]!.retry.key).toBeTruthy();
    // And the retry reuses that key against the server.
    api.set("POST /api/v1/intake/commit", committed);
    await user.click(screen.getByRole("button", { name: "Recent (1)" }));
    const recent = screen.getByRole("dialog", { name: "Recent scans" });
    await user.click(within(recent).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit").length).toBeGreaterThan(0));
    expect(api.callsTo("POST /api/v1/intake/commit").at(-1)!.headers.get("Idempotency-Key")).toBe(items[0]!.retry.key);
  });

  it("when the suggestion is no longer open the add continues by hand, without candidate_id", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved([isbnHit()]),
      "POST /api/v1/intake/commit": apiError(409, "CANDIDATE_NOT_OPEN", "closed", { candidate_id: "cb1", status: "ACCEPTED" }),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000019");
    await user.click(await screen.findByRole("button", { name: "Use this suggestion" }));
    const form = await screen.findByRole("form", { name: "Confirm add" });
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    expect(await screen.findByText(/already used or has expired/)).toBeInTheDocument();
    api.set("POST /api/v1/intake/commit", committed);
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(2));
    expect(api.callsTo("POST /api/v1/intake/commit")[1]!.body).not.toHaveProperty("candidate_id");
  });
});
