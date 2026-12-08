/** The scan flow with AI: the saved state matches the note, and the photo is opt-in (M7 R1-05, R1-09). */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AI_POLL } from "@/features/ai/AiAssist";
import { resetSessionForTests } from "@/features/scan/session";
import { loggedIn, mockApi, nodeMultipart, renderApp, type MockReply } from "./helpers";
import { candidateView, suggestedField } from "./fixtures-metadata";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

const status = {
  enabled: true,
  usable: true,
  reason: null,
  endpoint_host: "models.garage.lan",
  model: "llava-1.6",
  image_transfer: "confirm",
  max_image_bytes: 4194304,
  plain_http: false,
  notice: "The photo or text you choose is sent to models.garage.lan (model llava-1.6). Nothing is sent until you press Send to AI.",
};

const input = { raw: "x", symbology: null, addon: null, media_hint: null, scheme: null };
const classification = { input_scheme: "EAN_13", scheme: "ISBN_13", normalized_value: "x", validation_state: "VALID", isbn_10: null };
const noMatch: MockReply = { body: { input, classification, normalized_identifiers: [], match_status: "NONE", matches: [], candidates: [], needs_review: false, warnings: [] } };

const committed: MockReply = {
  status: 201,
  body: {
    work: { id: "w9", type: "BOOK", title: "The Glass Orchard", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w9" },
    additional_works: [],
    release: { id: "r9", label: "Paperback", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r9" },
    holding: { id: "h9", ownership_kind: "PHYSICAL", status: "OWNED", revision: 1, ui_url: "/holdings/h9" },
    identifier: {},
    created: { work: true, release: true, holding: true, additional_works: [], identifier: true },
    warnings: [],
  },
};

const aiCandidate = () =>
  candidateView({
    id: "ca1",
    source_kind: "AI",
    provider: "ai:openai_compatible",
    provider_item_id: null,
    candidate_kind: "WORK_AND_RELEASE",
    matched_work_id: null,
    matched_release_id: null,
    suggested: { "work.title": suggestedField("The Glass Orchard", "TITLE_ONLY", "FRONT_COVER: THE GLASS ORCHARD (CLEARLY_VISIBLE)") },
    confidence_category: "TITLE_ONLY",
  });

const analysis = (state: "PROVISIONAL" | "NEEDS_VERIFICATION", over: Record<string, unknown> = {}) => ({
  id: "an1",
  state: "SUCCEEDED",
  source: { kind: "TEXT", image_id: null, description: "x" },
  model: { model: "llava-1.6", endpoint_host: "models.garage.lan", prompt_version: "p/1", schema_version: "s/1" },
  actor: { kind: "user", id: "u1", label: "user:ada" },
  created_at: "2026-11-08T10:00:00.000Z",
  completed_at: "2026-11-08T10:00:09.000Z",
  error: null,
  extraction: { title: { value: "The Glass Orchard", evidence: { text: "THE GLASS ORCHARD", location: "FRONT_COVER" }, certainty: "CLEARLY_VISIBLE" } },
  cross_check: { identifiers: [], providers: [], warnings: [], suggested_metadata_state: state },
  candidate: aiCandidate(),
  provider_candidates: [],
  ...over,
});

const queued = { analysis: analysis("NEEDS_VERIFICATION", { state: "PENDING", extraction: null, cross_check: null, candidate: null }), created: true, warnings: [] };

const original = { ...AI_POLL };
beforeEach(() => {
  Object.assign(AI_POLL, { interval: 5, maxMs: 3000 });
  vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
  resetSessionForTests();
});
afterEach(() => {
  Object.assign(AI_POLL, original);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function describeIt(a: ReturnType<typeof analysis>) {
  const api = mockApi({
    ...loggedIn,
    "GET /api/v1/ai/status": { body: status },
    "POST /api/v1/intake/resolve": noMatch,
    "POST /api/v1/ai/analyses": { status: 202, body: queued },
    "GET /api/v1/ai/analyses/an1": { body: a },
    "POST /api/v1/intake/commit": committed,
  });
  const user = userEvent.setup();
  renderApp("/scan");
  const box = await screen.findByLabelText("Enter code");
  await user.type(box, "9780000000019");
  await user.click(screen.getByRole("button", { name: "Look up" }));
  const sheet = await screen.findByRole("dialog", { name: "Scan result" });
  await user.click(within(sheet).getByRole("button", { name: /Describe it/ }));
  const gate = await within(sheet).findByRole("form", { name: "Ask AI" });
  await user.type(within(gate).getByLabelText("Describe it"), "The Glass Orchard");
  await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
  await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
  await screen.findByTestId("ai-result");
  return { api, user };
}

describe("scan flow: the saved state is the one the note announces", () => {
  it.each(["NEEDS_VERIFICATION", "PROVISIONAL"] as const)("saves the new Work and Release as %s", async (state) => {
    const { api, user } = await describeIt(analysis(state));
    expect(screen.getByTestId("ai-state-note")).toHaveTextContent(state === "PROVISIONAL" ? "Provisional" : "Needs verification");
    await user.click(screen.getByRole("button", { name: "Use this suggestion" }));
    const form = await screen.findByRole("form", { name: "Confirm add" });
    await user.click(within(form).getByRole("button", { name: "Add format" }));
    await user.selectOptions(await within(form).findByLabelText("Format 1"), "PAPERBACK");
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/intake/commit")[0]!.body as Record<string, Record<string, unknown>>;
    expect(body["work"]).toMatchObject({ metadata_state: state });
    expect(body["release"]).toMatchObject({ metadata_state: state });
  });
});

describe("scan flow: the photo is opt-in and offered without a candidate", () => {
  it("starts unticked, is offered when the AI produced no candidate, and attaches only when ticked", async () => {
    const makeFile = await nodeMultipart();
    const upload = { kind: "UPLOAD", image_id: null, description: null, image_kind: "COVER", attachable: true, attached_image_id: null };
    const a = analysis("NEEDS_VERIFICATION", { source: upload, extraction: null, cross_check: null, candidate: null });
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/ai/status": { body: status },
      "POST /api/v1/intake/resolve": noMatch,
      "POST /api/v1/ai/analyses": { status: 202, body: { ...queued, analysis: { ...a, state: "PENDING" } } },
      "GET /api/v1/ai/analyses/an1": { body: a },
      "POST /api/v1/intake/commit": committed,
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await user.type(await screen.findByLabelText("Enter code"), "9780000000019");
    await user.click(screen.getByRole("button", { name: "Look up" }));
    await screen.findByTestId("state-none");
    await user.upload(await screen.findByTestId("ai-photo-input"), makeFile(new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]), "cover.jpg", "image/jpeg"));
    const gate = await screen.findByRole("form", { name: "Ask AI" });
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    expect(screen.queryByRole("button", { name: "Use this suggestion" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add by hand and keep the photo" }));

    const form = await screen.findByRole("form", { name: "Confirm add" });
    const keep = within(within(form).getByTestId("ai-keep-photo")).getByRole("checkbox");
    expect(keep).toBeChecked(); // pressing "Add by hand and keep the photo" is the opt-in
    expect(within(form).getByTestId("ai-keep-photo")).toHaveTextContent("If you don't keep it, the server deletes it within about a day.");
    await user.type(within(form).getByLabelText("Title"), "Typed By Hand");
    await user.click(within(form).getByRole("button", { name: "Add format" }));
    await user.selectOptions(await within(form).findByLabelText("Format 1"), "PAPERBACK");
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/intake/commit")[0]!.body as Record<string, unknown>;
    expect(body["attach_analysis_image"]).toBe("an1");
    expect(body).not.toHaveProperty("candidate_id");
  });
});
