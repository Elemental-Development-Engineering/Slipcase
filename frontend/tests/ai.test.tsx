import type { ImageView } from "@/lib/api/images";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AI_POLL } from "@/features/ai/AiAssist";
import { apiError, loggedIn, mockApi, renderApp, settingsBody } from "./helpers";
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
  plain_http: true,
  notice: "The photo or text you choose is sent to models.garage.lan (model llava-1.6) over plain HTTP. Nothing is sent until you press Send to AI.",
  ...over,
});

const ev = (text: string, location = "FRONT_COVER") => ({ text, location });

const aiCandidate = (over: Record<string, unknown> = {}) =>
  candidateView({
    id: "ca1",
    source_kind: "AI",
    provider: "ai:openai_compatible",
    provider_item_id: null,
    candidate_kind: "WORK_AND_RELEASE",
    matched_work_id: null,
    matched_release_id: null,
    suggested: {
      "work.title": suggestedField("The Glass Orchard", "TITLE_ONLY", "FRONT_COVER: THE GLASS ORCHARD (CLEARLY_VISIBLE)"),
      "work.creators": suggestedField([{ name: "Mira Example", role: "AUTHOR" }], "TITLE_ONLY", "FRONT_COVER: MIRA EXAMPLE (CLEARLY_VISIBLE)"),
      "release.release_year": suggestedField(2009, "UNVERIFIED_RELEASE", "BACK_COVER: 2009 (PARTLY_VISIBLE)"),
      "release.identifiers": suggestedField([{ scheme: "ISBN_13", value: "9780000000019" }], "UNVERIFIED_RELEASE", "BACK_COVER: ISBN (PARTLY_VISIBLE)"),
    },
    confidence_category: "TITLE_ONLY",
    provenance: { provider: "ai:openai_compatible", retrieved_at: "2026-11-08T10:00:09.300Z", source_url: "http://models.garage.lan/v1/chat/completions", payload_sha256: null, attribution: "Suggested by AI model llava-1.6; not verified.", from_cache: false },
    ...over,
  });

const analysis = (over: Record<string, unknown> = {}) => ({
  id: "an1",
  state: "SUCCEEDED",
  source: { kind: "TEXT", image_id: null, description: "x" },
  model: { model: "llava-1.6", endpoint_host: "models.garage.lan", prompt_version: "p/1", schema_version: "s/1" },
  actor: { kind: "user", id: "u1", label: "user:ada" },
  created_at: "2026-11-08T10:00:00.000Z",
  completed_at: "2026-11-08T10:00:09.000Z",
  error: null,
  extraction: {
    title: { value: "The Glass Orchard", evidence: ev("THE GLASS ORCHARD"), certainty: "CLEARLY_VISIBLE" },
    creators: [{ name: "Mira Example", role: "AUTHOR", evidence: ev("MIRA EXAMPLE"), certainty: "CLEARLY_VISIBLE" }],
    identifiers: [{ scheme: "ISBN_13", raw_value: "978-0-00-000001-9", evidence: ev("ISBN 978-0-00-000001-9", "BACK_COVER"), certainty: "PARTLY_VISIBLE" }],
  },
  cross_check: {
    identifiers: [{ scheme: "ISBN_13", raw_value: "978-0-00-000001-9", normalized_value: "9780000000019", status: "UNCONFIRMED", local_matches: [], provider_candidate_ids: [] }],
    providers: [],
    warnings: [],
    suggested_metadata_state: "NEEDS_VERIFICATION",
  },
  candidate: aiCandidate(),
  provider_candidates: [],
  ...over,
});

const queued = (a = analysis({ state: "PENDING", extraction: null, cross_check: null, candidate: null })) => ({ analysis: a, created: true, warnings: [] });

const base = (over: Record<string, unknown> = {}) => ({
  ...loggedIn,
  "GET /api/v1/ai/status": { body: status(over) },
});

const saved = { work: { id: "w9", title: "Edited Orchard", type: "BOOK", metadata_state: "NEEDS_VERIFICATION", revision: 1, ui_url: "" }, release: { id: "r9", label: "Paperback", metadata_state: "NEEDS_VERIFICATION", revision: 1, ui_url: "" }, holding: null, created: { work: true, release: true, holding: false }, warnings: [] };

const original = { ...AI_POLL };
beforeEach(() => {
  Object.assign(AI_POLL, { interval: 5, maxMs: 3000 });
});
afterEach(() => {
  Object.assign(AI_POLL, original);
  vi.unstubAllGlobals();
});

async function openDescribe(user: ReturnType<typeof userEvent.setup>) {
  renderApp("/add");
  await user.click(await screen.findByRole("button", { name: /Describe it/ }));
  return screen.findByRole("form", { name: "Ask AI" });
}

describe("outbound notice gate (M7-06)", () => {
  it("shows the notice, host and plain-HTTP warning, and sends nothing until the box is ticked and Send pressed", async () => {
    const api = mockApi({ ...base(), "POST /api/v1/ai/analyses": { status: 202, body: queued() }, "GET /api/v1/ai/analyses/an1": { body: analysis() } });
    const user = userEvent.setup();
    const gate = await openDescribe(user);

    expect(within(gate).getByTestId("ai-notice-text")).toHaveTextContent("Nothing is sent until you press Send to AI.");
    expect(within(gate).getByTestId("ai-endpoint-host")).toHaveTextContent("models.garage.lan");
    expect(within(gate).getByText(/leaves your homelab/)).toBeInTheDocument();
    expect(within(gate).getByTestId("ai-plain-http")).toHaveTextContent(/plain HTTP/i);

    await user.type(within(gate).getByLabelText("Describe it"), "Green paperback, The Glass Orchard");
    const send = within(gate).getByRole("button", { name: "Send to AI" });
    expect(send).toBeDisabled();
    await user.click(send); // disabled: still nothing
    expect(api.callsTo("POST /api/v1/ai/analyses")).toHaveLength(0);

    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    expect(send).toBeEnabled();
    expect(api.callsTo("POST /api/v1/ai/analyses")).toHaveLength(0);
    await user.click(send);
    await waitFor(() => expect(api.callsTo("POST /api/v1/ai/analyses")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/ai/analyses")[0]!.body).toMatchObject({ description: "Green paperback, The Glass Orchard", send_to_ai: true });
    expect(await screen.findByTestId("ai-result")).toBeInTheDocument();
  });

  it("offers only the description when image transfer is disabled", async () => {
    const image: ImageView = {
      id: "i1", owner: { kind: "RELEASE", id: "r1" }, role: "COVER", is_primary: true, position: 0, mime_type: "image/jpeg", width: 1, height: 1, byte_size: 1, sha256: "x",
      source: "USER_UPLOAD", provider: null, attribution: null, source_url: null,
      variants: [{ size: 320, width: 320, height: 480, mime_type: "image/webp", byte_size: 1, url: "/api/v1/images/i1/variant/320" }],
      variants_job_id: null, created_by: "user:ada", created_at: "", updated_at: "",
    };
    mockApi({
      ...base({ image_transfer: "none" }),
      "GET /api/v1/releases/r1": { body: releaseDetail({ images: noImages([image], "i1") }) },
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
    });
    renderApp("/releases/r1?tab=photos");
    const panel = await screen.findByRole("region", { name: "Photos" });
    expect(await within(panel).findByRole("button", { name: /Describe it to AI/ })).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: /^Open cover/ }));
    expect(within(screen.getByRole("dialog", { name: "Cover (front) photo" })).queryByRole("button", { name: /Ask AI to suggest details/ })).not.toBeInTheDocument();
  });

  it("shows why AI is unusable and offers no send", async () => {
    mockApi(base({ usable: false, reason: "not_configured" }));
    renderApp("/add");
    expect(await screen.findByText(/no endpoint or model configured/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Describe it/ })).not.toBeInTheDocument();
  });
});

describe("failure keeps manual entry", () => {
  it("shows the fixed message, and Continue manually leaves what was typed", async () => {
    mockApi({
      ...base(),
      "POST /api/v1/ai/analyses": { status: 202, body: queued() },
      "GET /api/v1/ai/analyses/an1": { body: analysis({ state: "FAILED", extraction: null, cross_check: null, candidate: null, error: { code: "ai_http_error", message: "The AI endpoint answered 500." } }) },
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Typed By Hand");
    await user.click(screen.getByRole("button", { name: /Describe it/ }));
    const gate = await screen.findByRole("form", { name: "Ask AI" });
    await user.type(within(gate).getByLabelText("Describe it"), "something");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));

    const failed = await screen.findByTestId("ai-failed");
    expect(failed).toHaveTextContent("The AI model server answered with an error.");
    await user.click(within(failed).getByRole("button", { name: "Continue manually" }));
    expect(screen.queryByTestId("ai-failed")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Title")).toHaveValue("Typed By Hand");
  });

  it.each([
    ["internal", "Something went wrong on the server; you can continue manually."],
    ["interrupted", "The server restarted while the AI model was working. Nothing was sent again."],
  ])("shows the fixed message for %s", async (code, message) => {
    mockApi({
      ...base(),
      "POST /api/v1/ai/analyses": { status: 202, body: queued() },
      "GET /api/v1/ai/analyses/an1": { body: analysis({ state: "FAILED", extraction: null, cross_check: null, candidate: null, error: { code, message: "server text" } }) },
    });
    const user = userEvent.setup();
    const gate = await openDescribe(user);
    await user.type(within(gate).getByLabelText("Describe it"), "something");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    expect(await screen.findByTestId("ai-failed")).toHaveTextContent(message);
  });

  it("lets the person stop waiting", async () => {
    mockApi({
      ...base(),
      "POST /api/v1/ai/analyses": { status: 202, body: queued() },
      "GET /api/v1/ai/analyses/an1": { body: analysis({ state: "RUNNING", extraction: null, cross_check: null, candidate: null }) },
    });
    const user = userEvent.setup();
    const gate = await openDescribe(user);
    await user.type(within(gate).getByLabelText("Describe it"), "something");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await user.click(await screen.findByRole("button", { name: "Stop waiting" }));
    expect(await screen.findByTestId("ai-failed")).toHaveTextContent(/stopped waiting/);
  });
});

describe("candidate preview and confirmation (M7-05)", () => {
  async function toReview(extra: Record<string, unknown> = {}) {
    const api = mockApi({
      ...base(),
      "POST /api/v1/ai/analyses": { status: 202, body: queued() },
      "GET /api/v1/ai/analyses/an1": { body: analysis() },
      "POST /api/v1/catalog-entries": { status: 201, body: saved },
      ...extra,
    });
    const user = userEvent.setup();
    const gate = await openDescribe(user);
    await user.type(within(gate).getByLabelText("Describe it"), "The Glass Orchard");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    return { api, user };
  }

  it("labels the source, shows evidence and marks an unconfirmed identifier", async () => {
    await toReview();
    const result = screen.getByTestId("ai-result");
    expect(within(result).getByTestId("ai-source-label")).toHaveTextContent("AI suggestion");
    expect(within(result).getAllByTestId("ai-evidence")[0]).toHaveTextContent(/front cover.*THE GLASS ORCHARD.*clearly visible/);
    const status = within(result).getByTestId("ai-identifier-status");
    expect(status).toHaveAttribute("data-status", "UNCONFIRMED");
    expect(status).toHaveTextContent(/Unconfirmed/);
    expect(within(result).getByTestId("ai-state-note")).toHaveTextContent(/Needs verification.*never marked Verified/);
  });

  it("builds the commit from accepted, edited and skipped fields", async () => {
    const { api, user } = await toReview();
    const fields = screen.getByTestId("ai-fields");
    await user.clear(within(fields).getByLabelText("Title (from AI)"));
    await user.type(within(fields).getByLabelText("Title (from AI)"), "Edited Orchard");
    await user.click(within(fields).getByRole("checkbox", { name: /Use edition year from AI/ })); // skip
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));

    expect(screen.getByLabelText("Title")).toHaveValue("Edited Orchard");
    expect(screen.getByRole("button", { name: /^Edition & series details/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: /^Barcodes & IDs/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByLabelText("Edition year")).toHaveValue("");
    expect(screen.getByLabelText("How well known")).toHaveValue("NEEDS_VERIFICATION");
    expect(screen.getByTestId("ai-in-use")).toHaveTextContent(/AI suggestion/);

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["candidate_id"]).toBe("ca1");
    // The edited title is the person's own; the year was skipped; creators and codes were kept.
    expect(body["confirmed_fields"]).toEqual(["work.creators", "release.identifiers"]);
    expect(body["work"]).toMatchObject({ title: "Edited Orchard", metadata_state: "NEEDS_VERIFICATION" });
    expect((body["work"] as Record<string, unknown>)["creators"]).toBeUndefined();
    expect(body["release"]).toMatchObject({ metadata_state: "NEEDS_VERIFICATION" });
  });

  it("confirms an unchanged title and year", async () => {
    const { api, user } = await toReview();
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["confirmed_fields"]).toEqual(["work.title", "work.creators", "release.release_year", "release.identifiers"]);
  });

  it("prefills the creators editor and keeps work.creators confirmed while the rows are unchanged", async () => {
    const { api, user } = await toReview();
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    expect(screen.getByLabelText("Creator 1 name")).toHaveValue("Mira Example");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["confirmed_fields"]).toContain("work.creators");
    expect((body["work"] as Record<string, unknown>)["creators"]).toBeUndefined();
  });

  it("keeps a creator the person typed when the AI creators are not accepted", async () => {
    const { api, user } = await toReview();
    await user.click(screen.getByRole("button", { name: "Add creator" }));
    await user.type(screen.getByLabelText("Creator 1 name"), "Sam Typed");
    await user.click(within(screen.getByTestId("ai-fields")).getByRole("checkbox", { name: /Use creators from AI/ }));
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    expect(screen.getByLabelText("Creator 1 name")).toHaveValue("Sam Typed");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["confirmed_fields"]).not.toContain("work.creators");
    expect((body["work"] as Record<string, unknown>)["creators"]).toEqual([{ name: "Sam Typed", role: "AUTHOR", role_detail: null }]);
  });

  it("sends the editor's full creator list as the person's own once they add a creator", async () => {
    const { api, user } = await toReview();
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    await user.click(screen.getByRole("button", { name: "Add creator" }));
    await user.type(screen.getByLabelText("Creator 2 name"), "Sam Typed");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;
    expect(body["confirmed_fields"]).not.toContain("work.creators");
    expect((body["work"] as Record<string, unknown>)["creators"]).toEqual([
      { name: "Mira Example", role: "AUTHOR", role_detail: null },
      { name: "Sam Typed", role: "AUTHOR", role_detail: null },
    ]);
  });

  it("explains the refusal when an AI entry is committed as Verified", async () => {
    const { user } = await toReview({
      "POST /api/v1/catalog-entries": apiError(422, "ai_candidate_not_verifiable", "An AI suggestion cannot create a Verified entry."),
    });
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
    await user.selectOptions(screen.getByLabelText("How well known"), "VERIFIED");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/cannot make an entry Verified/)).toBeInTheDocument();
    expect(screen.queryByText(/^Added$/)).not.toBeInTheDocument();
  });

  it("declines the suggestion", async () => {
    const { api, user } = await toReview({ "POST /api/v1/metadata/candidates/ca1/decline": { body: { candidate: aiCandidate({ status: "DECLINED" }), warnings: [] } } });
    await user.click(screen.getByRole("button", { name: "Decline suggestion" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/ca1/decline")).toHaveLength(1));
    expect(screen.queryByTestId("ai-result")).not.toBeInTheDocument();
  });

  it("renders model text as plain text, never as markup or a link", async () => {
    const evil = '<img src=x onerror=alert(1)> <a href="http://evil.example">click</a>';
    mockApi({
      ...base(),
      "POST /api/v1/ai/analyses": { status: 202, body: queued() },
      "GET /api/v1/ai/analyses/an1": {
        body: analysis({
          extraction: { title: { value: evil, evidence: ev(evil), certainty: "INFERRED" } },
          candidate: aiCandidate({ suggested: { "work.title": suggestedField(evil, "TITLE_ONLY", evil) } }),
        }),
      },
    });
    const user = userEvent.setup();
    const gate = await openDescribe(user);
    await user.type(within(gate).getByLabelText("Describe it"), "x");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    const result = await screen.findByTestId("ai-result");
    expect(result.querySelector("img, a")).toBeNull();
    expect(result).toHaveTextContent("<img src=x onerror=alert(1)>");
  });
});

describe("existing item (photo): accept with overwrite", () => {
  it("warns before an AI value replaces a person's value and sends overwrite_confirmed", async () => {
    const image: ImageView = {
      id: "i1", owner: { kind: "RELEASE", id: "r1" }, role: "COVER", is_primary: true, position: 0, mime_type: "image/jpeg", width: 1, height: 1, byte_size: 1, sha256: "x",
      source: "USER_UPLOAD", provider: null, attribution: null, source_url: null,
      variants: [{ size: 320, width: 320, height: 480, mime_type: "image/webp", byte_size: 1, url: "/api/v1/images/i1/variant/320" }],
      variants_job_id: null, created_by: "user:ada", created_at: "", updated_at: "",
    };
    const matched = aiCandidate({
      matched_release_id: "r1",
      suggested: {
        "release.edition_name": suggestedField("Third printing", "UNVERIFIED_RELEASE", "FRONT_COVER: THIRD PRINTING (CLEARLY_VISIBLE)"),
        "release.release_year": suggestedField(1995, "UNVERIFIED_RELEASE", "BACK_COVER: 1995 (PARTLY_VISIBLE)"),
      },
    });
    const api = mockApi({
      ...base(),
      "GET /api/v1/releases/r1": { body: releaseDetail({ images: noImages([image], "i1") }) },
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/ai/analyses": { status: 202, body: queued(analysis({ id: "an2", state: "PENDING", extraction: null, cross_check: null, candidate: null, source: { kind: "IMAGE", image_id: "i1", description: null } })) },
      "GET /api/v1/ai/analyses/an2": { body: analysis({ id: "an2", candidate: matched, extraction: { title: null }, source: { kind: "IMAGE", image_id: "i1", description: null } }) },
      "POST /api/v1/metadata/candidates/ca1/accept": { body: { applied: ["release.edition_name", "release.release_year"], unchanged: [], candidate: matched, release: releaseDetail(), work: null, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=photos");
    const panel = await screen.findByRole("region", { name: "Photos" });
    expect(within(panel).queryByRole("button", { name: "Ask AI to suggest details" })).not.toBeInTheDocument();
    await user.click(await within(panel).findByRole("button", { name: /^Open cover/ }));
    const viewer = screen.getByRole("dialog", { name: "Cover (front) photo" });
    await user.click(within(viewer).getByRole("button", { name: "Ask AI to suggest details" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByLabelText("Describe it")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(dialog).getByRole("button", { name: "Send to AI" }));
    expect(api.callsTo("POST /api/v1/ai/analyses")[0]!.body).toMatchObject({ image_id: "i1", send_to_ai: true });

    expect(await within(dialog).findByTestId("locked")).toHaveTextContent(/kept unless you overwrite it/);
    await user.click(within(dialog).getByRole("checkbox", { name: /Overwrite my confirmed edition year/ }));
    await user.click(within(dialog).getByRole("button", { name: /Accept 2 fields/ }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/ca1/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/ca1/accept")[0]!.body).toEqual({
      fields: ["release.edition_name", "release.release_year"],
      overwrite_confirmed: true,
      expected_release_revision: 1,
    });
  });
});

describe("existing Verified item: accepting AI values (I22)", () => {
  async function review(verified: boolean, source: "AI" | "PROVIDER" = "AI", extra: Record<string, unknown> = {}) {
    const image: ImageView = {
      id: "i1", owner: { kind: "RELEASE", id: "r1" }, role: "COVER", is_primary: true, position: 0, mime_type: "image/jpeg", width: 1, height: 1, byte_size: 1, sha256: "x",
      source: "USER_UPLOAD", provider: null, attribution: null, source_url: null,
      variants: [{ size: 320, width: 320, height: 480, mime_type: "image/webp", byte_size: 1, url: "/api/v1/images/i1/variant/320" }],
      variants_job_id: null, created_by: "user:ada", created_at: "", updated_at: "",
    };
    const matched = aiCandidate({
      source_kind: source,
      matched_release_id: "r1",
      suggested: { "release.edition_name": suggestedField("Third printing", "UNVERIFIED_RELEASE", "FRONT_COVER: THIRD PRINTING (CLEARLY_VISIBLE)") },
    });
    mockApi({
      ...base(),
      "GET /api/v1/releases/r1": { body: releaseDetail({ images: noImages([image], "i1"), metadata_state: verified ? "VERIFIED" : "PROVISIONAL" }) },
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/ai/analyses": { status: 202, body: queued(analysis({ id: "an2", state: "PENDING", extraction: null, cross_check: null, candidate: null, source: { kind: "IMAGE", image_id: "i1", description: null } })) },
      "GET /api/v1/ai/analyses/an2": { body: analysis({ id: "an2", candidate: matched, extraction: { title: null }, source: { kind: "IMAGE", image_id: "i1", description: null } }) },
      ...extra,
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
    await within(dialog).findByRole("button", { name: /Accept 1 field/ });
    return { dialog, user };
  }

  it("warns plainly, before accepting, that AI values mark a Verified entry Needs verification", async () => {
    const { dialog } = await review(true);
    expect(within(dialog).getByTestId("ai-downgrade-warning")).toHaveTextContent("Accepting AI values marks this entry Needs verification.");
  });

  it("does not warn when the person edits the value, or the entry is not Verified", async () => {
    const edited = await review(true);
    await edited.user.type(within(edited.dialog).getByLabelText("Edition to apply"), " (mine)");
    expect(within(edited.dialog).queryByTestId("ai-downgrade-warning")).not.toBeInTheDocument();
  });

  it("says the entry is now Needs verification after the server downgraded it", async () => {
    const downgraded = { code: "AI_VALUE_DOWNGRADED_VERIFIED", message: "x", details: { entity: "release" } };
    const { dialog, user } = await review(true, "AI", {
      "POST /api/v1/metadata/candidates/ca1/accept": { body: { applied: ["release.edition_name"], unchanged: [], candidate: aiCandidate({ status: "ACCEPTED" }), release: releaseDetail(), work: null, warnings: [downgraded] } },
    });
    await user.click(within(dialog).getByRole("button", { name: /Accept 1 field/ }));
    expect(await screen.findByText(/This entry is now marked Needs verification\./)).toBeInTheDocument();
  });

  it("does not warn for a Provisional entry", async () => {
    const { dialog } = await review(false);
    expect(within(dialog).queryByTestId("ai-downgrade-warning")).not.toBeInTheDocument();
  });
});

describe("discarding the AI suggestion takes its values out of the form (R3-02)", () => {
  async function runAi(user: ReturnType<typeof userEvent.setup>, uncheck?: RegExp) {
    await user.click(await screen.findByRole("button", { name: /Describe it/ }));
    const gate = await screen.findByRole("form", { name: "Ask AI" });
    await user.type(within(gate).getByLabelText("Describe it"), "The Glass Orchard");
    await user.click(within(gate).getByRole("checkbox", { name: /I understand/ }));
    await user.click(within(gate).getByRole("button", { name: "Send to AI" }));
    await screen.findByTestId("ai-result");
    if (uncheck) await user.click(within(screen.getByTestId("ai-fields")).getByRole("checkbox", { name: uncheck }));
    await user.click(screen.getByRole("button", { name: "Use these in the form" }));
  }
  const api = () =>
    mockApi({
      ...base(),
      "POST /api/v1/ai/analyses": { status: 202, body: queued() },
      "GET /api/v1/ai/analyses/an1": { body: analysis() },
      "POST /api/v1/catalog-entries": { status: 201, body: saved },
    });
  const sentBody = (a: ReturnType<typeof api>) => a.callsTo("POST /api/v1/catalog-entries")[0]!.body as Record<string, unknown>;

  it("brings back the person's own title and sends no candidate_id", async () => {
    const a = api();
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Title A");
    await runAi(user);
    expect(screen.getByLabelText("Title")).toHaveValue("The Glass Orchard");
    await user.click(screen.getByRole("button", { name: "Discard the AI suggestion" }));
    expect(screen.queryByTestId("ai-in-use")).toBeNull();
    expect(screen.getByLabelText("Title")).toHaveValue("Title A");
    expect(screen.getByLabelText("Edition year")).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(a.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = sentBody(a);
    expect(body["candidate_id"]).toBeUndefined();
    expect(body["confirmed_fields"]).toBeUndefined();
    expect(body["work"]).toMatchObject({ title: "Title A" });
  });

  it("empties the fields the AI filled when nothing was there before", async () => {
    api();
    const user = userEvent.setup();
    renderApp("/add");
    await runAi(user);
    expect(screen.getByLabelText("Creator 1 name")).toHaveValue("Mira Example");
    await user.click(screen.getByRole("button", { name: "Discard the AI suggestion" }));
    expect(screen.getByLabelText("Title")).toHaveValue("");
    expect(screen.getByLabelText("Edition year")).toHaveValue("");
    expect(screen.queryByLabelText("Creator 1 name")).toBeNull();
    expect(screen.getByLabelText("How well known")).toHaveValue("PROVISIONAL");
  });

  it("does not let run 1's AI creators survive as the person's after run 2 is discarded", async () => {
    const a = api();
    const user = userEvent.setup();
    renderApp("/add");
    await runAi(user);
    expect(screen.getByLabelText("Creator 1 name")).toHaveValue("Mira Example");
    await runAi(user, /Use creators from AI/);
    await user.click(screen.getByRole("button", { name: "Discard the AI suggestion" }));
    expect(screen.queryByLabelText("Creator 1 name")).toBeNull();
    expect(screen.getByLabelText("Title")).toHaveValue("");
    await user.type(screen.getByLabelText("Title"), "Mine");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(a.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1));
    const body = sentBody(a);
    expect(body["candidate_id"]).toBeUndefined();
    expect((body["work"] as Record<string, unknown>)["creators"]).toBeUndefined();
  });

  it("keeps a field the person edited after the AI filled it", async () => {
    api();
    const user = userEvent.setup();
    renderApp("/add");
    await runAi(user);
    await user.type(screen.getByLabelText("Title"), " (mine)");
    await user.click(screen.getByRole("button", { name: "Discard the AI suggestion" }));
    expect(screen.getByLabelText("Title")).toHaveValue("The Glass Orchard (mine)");
    expect(screen.getByLabelText("Edition year")).toHaveValue("");
  });
});

describe("AI off", () => {
  it("renders nothing AI-related on the add page, the photos or the scan screen", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: releaseDetail() },
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
    });
    const view = renderApp("/add");
    await screen.findByRole("heading", { name: "Add a title" });
    await waitFor(() => expect(screen.queryByTestId("ai-entry")).not.toBeInTheDocument());
    expect(screen.queryByText(/AI/)).not.toBeInTheDocument();
    view.unmount();

    renderApp("/releases/r1?tab=photos");
    const panel = await screen.findByRole("region", { name: "Photos" });
    expect(within(panel).queryByText(/AI/)).not.toBeInTheDocument();
  });

  it("Settings shows a single read-only line", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/settings": { body: settingsBody("https://catalog.example.lan", "database") } });
    renderApp("/settings?tab=metadata");
    const section = await screen.findByTestId("ai-settings");
    expect(section).toHaveTextContent(/Off\./);
    expect(within(section).queryByText("Model")).not.toBeInTheDocument();
  });

  it("Settings lists the configuration read-only when on, with the key never shown", async () => {
    const body = settingsBody("https://catalog.example.lan", "database");
    body.ai = {
      ...body.ai, enabled: true, usable: true, reason: null, endpoint_host: "models.garage.lan", endpoint_scheme: "http", endpoint_port: 11434, model: "llava-1.6",
      api_key_configured: true, api_key_env: "AI_API_KEY", image_transfer: "none",
      warnings: [{ code: "AI_PLAIN_HTTP_ENDPOINT", message: "The AI endpoint uses plain HTTP: photos and text cross your network unencrypted.", details: {} }],
    };
    mockApi({ ...loggedIn, "GET /api/v1/settings": { body } });
    renderApp("/settings?tab=metadata");
    const section = await screen.findByTestId("ai-settings");
    expect(section).toHaveTextContent("http://models.garage.lan:11434");
    expect(section).toHaveTextContent("llava-1.6");
    expect(section).toHaveTextContent(/Key set\s*Yes/);
    expect(section).toHaveTextContent(/Never sent/);
    expect(section).toHaveTextContent(/plain HTTP/);
  });
});
