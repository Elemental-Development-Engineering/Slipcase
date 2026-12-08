import type { ImageView } from "@/lib/api/images";
/** M7-05 gaps: a photo of a new item to AI (keep it on the entry), and edited values on an existing item. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AI_POLL } from "@/features/ai/AiAssist";
import { buildAccept, editedValue } from "@/features/metadata/candidate-model";
import { apiError, loggedIn, mockApi, renderApp, nodeMultipart } from "./helpers";
import { noImages, releaseDetail } from "./fixtures";
import { candidatePage, candidateView, suggestedField } from "./fixtures-metadata";

const status = (over: Record<string, unknown> = {}) => ({
  enabled: true,
  usable: true,
  reason: null,
  endpoint_host: "models.garage.lan",
  model: "llava-1.6",
  image_transfer: "confirm",
  max_image_bytes: 4194304,
  plain_http: false,
  notice: "The photo or text you choose is sent to models.garage.lan (model llava-1.6). Nothing is sent until you press Send to AI.",
  ...over,
});

const base = (over: Record<string, unknown> = {}) => ({ ...loggedIn, "GET /api/v1/ai/status": { body: status(over) } });

const aiCandidate = (over: Record<string, unknown> = {}) =>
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
    ...over,
  });

const uploadSource = (over: Record<string, unknown> = {}) => ({ kind: "UPLOAD", image_id: null, description: null, image_kind: "COVER", attachable: true, attached_image_id: null, ...over });

const analysis = (over: Record<string, unknown> = {}) => ({
  id: "an1",
  state: "SUCCEEDED",
  source: uploadSource(),
  model: { model: "llava-1.6", endpoint_host: "models.garage.lan", prompt_version: "p/1", schema_version: "s/1" },
  actor: { kind: "user", id: "u1", label: "user:ada" },
  created_at: "2026-11-08T10:00:00.000Z",
  completed_at: "2026-11-08T10:00:09.000Z",
  error: null,
  extraction: { title: { value: "The Glass Orchard", evidence: { text: "THE GLASS ORCHARD", location: "FRONT_COVER" }, certainty: "CLEARLY_VISIBLE" } },
  cross_check: { identifiers: [], providers: [], warnings: [], suggested_metadata_state: "NEEDS_VERIFICATION" },
  candidate: aiCandidate(),
  provider_candidates: [],
  ...over,
});

const queued = () => ({ analysis: analysis({ state: "PENDING", extraction: null, cross_check: null, candidate: null }), created: true, warnings: [] });

const saved = (attached: string | null) => ({
  work: { id: "w9", title: "Edited Orchard", type: "BOOK", metadata_state: "NEEDS_VERIFICATION", revision: 1, ui_url: "" },
  release: { id: "r9", label: "Paperback", metadata_state: "NEEDS_VERIFICATION", revision: 1, ui_url: "" },
  holding: null,
  created: { work: true, release: true, holding: false },
  attached_image_id: attached,
  warnings: [],
});

let makeFile: Awaited<ReturnType<typeof nodeMultipart>>;
const cover = () => makeFile(new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3]), "cover.jpg", "image/jpeg");

const original = { ...AI_POLL };
beforeEach(async () => {
  Object.assign(AI_POLL, { interval: 5, maxMs: 3000 });
  makeFile = await nodeMultipart();
});
afterEach(() => {
  Object.assign(AI_POLL, original);
  vi.unstubAllGlobals();
});

/** Pick a photo on /add, tick the notice and send it; resolves on the review. */
async function sendPhoto(extra: Record<string, unknown> = {}) {
  const api = mockApi({
    ...base(),
    "POST /api/v1/ai/analyses": { status: 202, body: queued() },
    "GET /api/v1/ai/analyses/an1": { body: analysis() },
    "POST /api/v1/catalog-entries": { status: 201, body: saved("img9") },
    ...extra,
  });
  const user = userEvent.setup();
  renderApp("/add");
  await screen.findByRole("button", { name: /Use a photo/ });
  await user.upload(screen.getByTestId("ai-photo-input"), cover());
  const gate = await screen.findByRole("form", { name: "Ask AI" });
  return { api, user, gate };
}

describe("Use a photo (M7-05 gap 1)", () => {
  it("is offered on /add only when AI is usable and image transfer is allowed", async () => {
    mockApi(base({ image_transfer: "none" }));
    const view = renderApp("/add");
    expect(await screen.findByRole("button", { name: /Describe it/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Use a photo/ })).not.toBeInTheDocument();
    view.unmount();
    vi.unstubAllGlobals();

    mockApi(base());
    renderApp("/add");
    expect(await screen.findByRole("button", { name: /Use a photo/ })).toBeInTheDocument();
    const input = screen.getByTestId("ai-photo-input");
    expect(input).toHaveAttribute("accept", "image/*");
    expect(input).toHaveAttribute("capture", "environment");
  });

  it("is not offered with AI off", async () => {
    mockApi(loggedIn);
    renderApp("/add");
    await screen.findByRole("heading", { name: "Add a title" });
    expect(screen.queryByRole("button", { name: /Use a photo/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId("ai-photo-input")).not.toBeInTheDocument();
  });

  it("sends nothing until the notice is ticked, then posts the photo as multipart", async () => {
    const { api, user, gate } = await sendPhoto();
    expect(within(gate).getByTestId("ai-photo-preview")).toHaveTextContent("cover.jpg");
    expect(within(gate).getByTestId("ai-notice")).toBeInTheDocument();
    const send = within(gate).getByRole("button", { name: "Send to AI" });
    expect(send).toBeDisabled();
    await user.selectOptions(within(gate).getByLabelText("This photo shows"), "SPINE");
    await user.selectOptions(within(gate).getByLabelText("Kind of item (optional hint)"), "BOOK");
    expect(api.callsTo("POST /api/v1/ai/analyses")).toHaveLength(0);

    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(send);
    await waitFor(() => expect(api.callsTo("POST /api/v1/ai/analyses")).toHaveLength(1));
    const call = api.callsTo("POST /api/v1/ai/analyses")[0]!;
    expect(call.headers.get("content-type")).toMatch(/^multipart\/form-data/);
    expect(call.headers.get("idempotency-key")).toBeTruthy();
    expect(call.body).toEqual({ send_to_ai: "true", image_kind: "SPINE", work_type: "BOOK", file: { name: "cover.jpg", size: 7, type: "image/jpeg" } });
    expect(await screen.findByTestId("ai-result")).toBeInTheDocument();
  });

  it("keeps the photo only when the person ticks the box: the commit carries attach_analysis_image and the result says so", async () => {
    const { api, user, gate } = await sendPhoto();
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    expect(within(screen.getByTestId("ai-keep-photo")).getByRole("checkbox")).not.toBeChecked(); // opt-in
    expect(screen.getByTestId("ai-keep-photo")).toHaveTextContent("If you don't keep it, the server deletes it within about a day.");
    await user.click(within(screen.getByTestId("ai-keep-photo")).getByRole("checkbox"));
    const fields = screen.getByTestId("ai-fields");
    await user.clear(within(fields).getByLabelText("Title (from AI)"));
    await user.type(within(fields).getByLabelText("Title (from AI)"), "Edited Orchard");
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    expect(within(screen.getByTestId("ai-keep-photo-form")).getByRole("checkbox")).toBeChecked();
    expect(screen.getByRole("button", { name: /^Edition & series details/ })).toHaveAttribute("aria-expanded", "true");

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["attach_analysis_image"]).toBe("an1");
    // The only AI field was edited, so the title is the person's own and nothing from the candidate is confirmed.
    expect(body["work"]).toMatchObject({ title: "Edited Orchard" });
    expect((body["work"] as Record<string, unknown>)["metadata_state"]).not.toBe("VERIFIED");
    expect(await screen.findByTestId("photo-kept")).toBeInTheDocument();
  });

  it("leaves the photo out when the box is left unticked", async () => {
    const { api, user, gate } = await sendPhoto({ "POST /api/v1/catalog-entries": { status: 201, body: saved(null) } });
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    expect(within(screen.getByTestId("ai-keep-photo-form")).getByRole("checkbox")).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/catalog-entries")[0]!.body).not.toHaveProperty("attach_analysis_image");
    expect(screen.queryByTestId("photo-kept")).not.toBeInTheDocument();
  });

  it("explains a photo that can no longer be kept and unticks it, saving nothing", async () => {
    const used = apiError(422, "VALIDATION_FAILED", "Invalid.", { errors: [{ loc: ["body", "attach_analysis_image"], code: "analysis_image_used", message: "Already kept." }] });
    const { api, user, gate } = await sendPhoto({ "POST /api/v1/catalog-entries": used });
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    await user.click(within(screen.getByTestId("ai-keep-photo")).getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/can no longer be kept/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1);
    expect(within(screen.getByTestId("ai-keep-photo-form")).getByRole("checkbox")).not.toBeChecked();

    api.set("POST /api/v1/catalog-entries", { status: 201, body: saved(null) });
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(2));
    expect(api.callsTo("POST /api/v1/catalog-entries")[1]!.body).not.toHaveProperty("attach_analysis_image");
  });

  it("offers to keep the photo even when the AI produced no candidate", async () => {
    const noCandidate = analysis({ extraction: null, cross_check: null, candidate: null });
    const { api, user, gate } = await sendPhoto({ "GET /api/v1/ai/analyses/an1": { body: noCandidate } });
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    const keep = within(screen.getByTestId("ai-keep-photo")).getByRole("checkbox");
    expect(keep).not.toBeChecked();
    await user.click(keep);
    await user.click(screen.getByRole("button", { name: "Continue with this photo" }));
    expect(within(screen.getByTestId("ai-keep-photo-form")).getByRole("checkbox")).toBeChecked();
    await user.type(screen.getByLabelText("Title"), "Typed By Hand");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["attach_analysis_image"]).toBe("an1");
    expect(body).not.toHaveProperty("candidate_id");
    expect(body["work"]).toMatchObject({ title: "Typed By Hand", metadata_state: "PROVISIONAL" });
  });

  it("keeps a typed creator when the person continues with the photo and no candidate", async () => {
    const noCandidate = analysis({ extraction: null, cross_check: null, candidate: null });
    const { api, user, gate } = await sendPhoto({ "GET /api/v1/ai/analyses/an1": { body: noCandidate } });
    await user.click(screen.getByRole("button", { name: "Add creator" }));
    await user.type(screen.getByLabelText("Creator 1 name"), "Sam Typed");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    await user.click(screen.getByRole("button", { name: "Continue with this photo" }));
    expect(screen.getByLabelText("Creator 1 name")).toHaveValue("Sam Typed");
    await user.type(screen.getByLabelText("Title"), "Typed By Hand");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect((body["work"] as Record<string, unknown>)["creators"]).toEqual([{ name: "Sam Typed", role: "AUTHOR", role_detail: null }]);
  });

  it("shows an oversize photo as an image error, not an AI failure", async () => {
    const { user, gate } = await sendPhoto({ "POST /api/v1/ai/analyses": apiError(413, "REQUEST_TOO_LARGE", "Too large.") });
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/too large/i);
    expect(screen.queryByTestId("ai-result")).not.toBeInTheDocument();
  });
});

describe("edited values on an existing item (M7-05 gap 2)", () => {
  it("sends the person's correction as edited_values and only for edited fields", async () => {
    const image: ImageView = {
      id: "i1", owner: { kind: "RELEASE", id: "r1" }, role: "COVER", is_primary: true, position: 0, mime_type: "image/jpeg", width: 1, height: 1, byte_size: 1, sha256: "x",
      source: "USER_UPLOAD", provider: null, attribution: null, source_url: null,
      variants: [{ size: 320, width: 320, height: 480, mime_type: "image/webp", byte_size: 1, url: "/api/v1/images/i1/variant/320" }],
      variants_job_id: null, created_by: "user:ada", created_at: "", updated_at: "",
    };
    const matched = aiCandidate({
      matched_release_id: "r1",
      suggested: {
        "release.edition_name": suggestedField("Thrid printing", "UNVERIFIED_RELEASE", "FRONT_COVER: THIRD PRINTING (CLEARLY_VISIBLE)"),
        "release.publisher_or_studio": suggestedField("Harbor House", "UNVERIFIED_RELEASE", "SPINE: HARBOR HOUSE (CLEARLY_VISIBLE)"),
      },
    });
    const imageSource = { kind: "IMAGE", image_id: "i1", description: null, image_kind: null, attachable: false, attached_image_id: null };
    const api = mockApi({
      ...base(),
      "GET /api/v1/releases/r1": { body: releaseDetail({ images: noImages([image], "i1"), edition_name: null, publisher_or_studio: null }) },
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/ai/analyses": { status: 202, body: { ...queued(), analysis: analysis({ id: "an2", state: "PENDING", extraction: null, cross_check: null, candidate: null, source: imageSource }) } },
      "GET /api/v1/ai/analyses/an2": { body: analysis({ id: "an2", candidate: matched, extraction: { title: null }, source: imageSource }) },
      "POST /api/v1/metadata/candidates/ca1/accept": { body: { applied: ["release.edition_name", "release.publisher_or_studio"], unchanged: [], candidate: matched, release: releaseDetail(), work: null, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=photos");
    const panel = await screen.findByRole("region", { name: "Photos" });
    expect(within(panel).queryByRole("button", { name: "Ask AI to suggest details" })).not.toBeInTheDocument();
    await user.click(await within(panel).findByRole("button", { name: /^Open cover/ }));
    const viewer = screen.getByRole("dialog", { name: "Cover (front) photo" });
    await user.click(within(viewer).getByRole("button", { name: "Ask AI to suggest details" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(dialog).getByRole("button", { name: "Send to AI" }));

    const edition = await within(dialog).findByLabelText("Edition to apply");
    expect(edition).toHaveValue("Thrid printing");
    expect(within(dialog).queryByText(/accept it.*then edit/i)).not.toBeInTheDocument();
    await user.clear(edition);
    await user.type(edition, "Third printing");
    expect(within(dialog).getByText(/saved as your own value/)).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: /Accept 2 fields/ }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/ca1/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/ca1/accept")[0]!.body).toEqual({
      fields: ["release.edition_name", "release.publisher_or_studio"],
      overwrite_confirmed: false,
      expected_release_revision: 1,
      edited_values: { "release.edition_name": "Third printing" },
    });
  });
});

describe("editedValue / buildAccept", () => {
  it("treats unchanged text as the suggestion and keeps numbers numeric", () => {
    expect(editedValue("Third printing", undefined)).toBeUndefined();
    expect(editedValue("Third printing", " Third printing ")).toBeUndefined();
    expect(editedValue("Third printing", "Fourth")).toBe("Fourth");
    expect(editedValue(1995, "1995")).toBeUndefined();
    expect(editedValue(1995, "1996")).toBe(1996);
    expect(editedValue(1995, "about 1996")).toBe("about 1996"); // the server reports it like a PATCH would
  });

  it("adds edited_values only for selected, edited fields", () => {
    const c = aiCandidate({ matched_release_id: "r1" }) as Parameters<typeof buildAccept>[0];
    const choices = [
      { field: "release.edition_name", selected: true, overwrite: false, edited: "Third printing" },
      { field: "release.release_year", selected: false, overwrite: false, edited: 1996 },
      { field: "release.publisher_or_studio", selected: true, overwrite: false },
    ];
    expect(buildAccept(c, choices, { work: undefined, release: 4 }, {})).toEqual({
      fields: ["release.edition_name", "release.publisher_or_studio"],
      overwrite_confirmed: false,
      expected_release_revision: 4,
      edited_values: { "release.edition_name": "Third printing" },
    });
    expect(buildAccept(c, [{ field: "release.edition_name", selected: true, overwrite: false }], { work: undefined, release: 4 }, {})).not.toHaveProperty("edited_values");
  });
});
