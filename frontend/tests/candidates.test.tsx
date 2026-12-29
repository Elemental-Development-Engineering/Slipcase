import type { PropsWithChildren } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { adminUser, apiError, loggedIn, meBody, mockApi, openMore, renderApp } from "./helpers";
import { identifierView, releaseDetail, workDetail } from "./fixtures";
import { candidatePage, candidateView, jobView, provEntry, suggestedField } from "./fixtures-metadata";
import { POLL, useEnrich } from "@/features/metadata/useEnrich";

const acceptOk = (over: Record<string, unknown> = {}) => ({
  body: {
    candidate: candidateView({ status: "ACCEPTED" }),
    applied: ["work.description"],
    unchanged: [],
    work: workDetail({ revision: 3 }),
    release: null,
    warnings: [],
    ...over,
  },
});

const base = (work = workDetail()) => ({
  ...loggedIn,
  "GET /api/v1/works/w1": { body: work },
  "GET /api/v1/metadata/candidates": { body: candidatePage([candidateView()]) },
});

describe("candidates on a Work", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows each open candidate separately with a field-by-field preview and attribution", async () => {
    const two = candidateView({
      id: "c2",
      provider: "tmdb",
      suggested: { "work.description": suggestedField("A different story.", "TITLE_ONLY") },
      confidence_category: "TITLE_ONLY",
      // The backend's real TMDB attribution (providers/tmdb.py TMDB_ATTRIBUTION).
      provenance: { ...candidateView().provenance, provider: "tmdb", attribution: "This product uses the TMDB API but is not endorsed or certified by TMDB." },
    });
    mockApi({ ...base(), "GET /api/v1/metadata/candidates": { body: candidatePage([candidateView(), two]) } });
    renderApp("/works/w1");
    const tab = await screen.findByRole("tab", { name: "Metadata & IDs" });
    expect(await within(tab).findByTestId("tab-dot")).toBeVisible();
    expect(screen.queryByRole("region", { name: "Metadata suggestions" })).not.toBeInTheDocument();
    await userEvent.click(tab);
    const cards = await screen.findAllByTestId("candidate-card");
    expect(cards).toHaveLength(2);
    // Never merged: each card has its own description suggestion.
    expect(within(cards[0]!).getByText("A glass orchard.")).toBeInTheDocument();
    expect(within(cards[1]!).getByText("A different story.")).toBeInTheDocument();
    expect(within(cards[0]!).getByTestId("attribution")).toHaveTextContent("Data from Open Library");
    // Shown exactly once: the backend attribution already contains the TMDB notice.
    expect(within(cards[1]!).getByTestId("attribution").textContent).toBe("This product uses the TMDB API but is not endorsed or certified by TMDB.");
    expect(within(cards[0]!).getAllByText(/Now:/).length).toBeGreaterThan(0);
    expect(within(cards[0]!).getAllByText(/Evidence: provider text/).length).toBe(3);
  });

  it("a read-only user sees suggestions but no field choices, Accept or Decline", async () => {
    const viewer = { ...meBody, user: { ...adminUser, role: "viewer" as const }, effective_scopes: ["catalog:read"] };
    const work = workDetail({ field_provenance: { original_year: provEntry({ user_confirmed: true }) } });
    mockApi({ ...base(work), "GET /api/v1/auth/me": { body: viewer } });
    renderApp("/works/w1?tab=metadata");
    const card = await screen.findByTestId("candidate-card");
    expect(within(card).getByText("A glass orchard.")).toBeInTheDocument();
    expect(within(card).getByTestId("attribution")).toBeInTheDocument();
    expect(within(card).queryByRole("button")).not.toBeInTheDocument();
    expect(within(card).queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("adds the TMDB notice when a TMDB attribution lacks it", async () => {
    const tmdb = candidateView({ provider: "tmdb", provenance: { ...candidateView().provenance, provider: "tmdb", attribution: "Data from TMDB" } });
    mockApi({ ...base(), "GET /api/v1/metadata/candidates": { body: candidatePage([tmdb]) } });
    renderApp("/works/w1?tab=metadata");
    expect((await screen.findByTestId("attribution")).textContent).toBe("Data from TMDB This product uses the TMDB API but is not endorsed or certified by TMDB.");
  });

  it("accepts the chosen fields with the expected revision and an idempotency key", async () => {
    const api = mockApi({ ...base(), "POST /api/v1/metadata/candidates/c1/accept": acceptOk() });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Accept 1 field" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")).toHaveLength(1));
    const call = api.callsTo("POST /api/v1/metadata/candidates/c1/accept")[0]!;
    expect(call.body).toEqual({ fields: ["work.description"], overwrite_confirmed: false, expected_work_revision: 2 });
    expect(call.headers.get("Idempotency-Key")).toBeTruthy();
    expect(await screen.findByTestId("candidate-notice")).toHaveTextContent("Applied Description from Open Library");
  });

  it("locks fields the user confirmed; they change only through an explicit overwrite choice", async () => {
    const work = workDetail({ field_provenance: { original_year: provEntry({ user_confirmed: true }) } });
    const api = mockApi({ ...base(work), "POST /api/v1/metadata/candidates/c1/accept": acceptOk() });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    const card = await screen.findByTestId("candidate-card");
    const yearRow = card.querySelector('[data-field="work.original_year"]') as HTMLElement;
    expect(within(yearRow).getByTestId("locked")).toHaveTextContent("Confirmed by you");
    const overwrite = within(yearRow).getByRole("checkbox", { name: /Overwrite my confirmed year/ });
    expect(overwrite).not.toBeChecked();

    // Default accept leaves the locked year alone.
    await user.click(screen.getByRole("button", { name: "Accept 1 field" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")[0]!.body).toMatchObject({ fields: ["work.description"], overwrite_confirmed: false });
  });

  it("sends overwrite_confirmed only when the user ticks the overwrite box", async () => {
    const work = workDetail({ field_provenance: { original_year: provEntry() } });
    const api = mockApi({ ...base(work), "POST /api/v1/metadata/candidates/c1/accept": acceptOk() });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("checkbox", { name: /Overwrite my confirmed year/ }));
    await user.click(screen.getByRole("button", { name: "Accept 2 fields" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")[0]!.body).toEqual({
      fields: ["work.description", "work.original_year"],
      overwrite_confirmed: true,
      expected_work_revision: 2,
    });
  });

  it("on 409 refetches the Work and explains the conflict instead of losing the choice silently", async () => {
    const api = mockApi({
      ...base(),
      "POST /api/v1/metadata/candidates/c1/accept": apiError(409, "REVISION_CONFLICT", "Work was modified.", { current_revision: 3 }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Accept 1 field" }));
    expect(await screen.findByTestId("candidate-alert")).toHaveTextContent("changed since you opened it");
    expect(api.callsTo("GET /api/v1/works/w1").length).toBeGreaterThanOrEqual(2);
  });

  it("treats 428 the same way and CANDIDATE_NOT_OPEN as already decided", async () => {
    const api = mockApi({ ...base(), "POST /api/v1/metadata/candidates/c1/accept": apiError(428, "PRECONDITION_REQUIRED", "Needs revision.") });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Accept 1 field" }));
    expect(await screen.findByTestId("candidate-alert")).toHaveTextContent("changed since you opened it");
    api.set("POST /api/v1/metadata/candidates/c1/accept", apiError(409, "CANDIDATE_NOT_OPEN", "Closed.", { status: "ACCEPTED" }));
    await user.click(screen.getByRole("button", { name: "Accept 1 field" }));
    await waitFor(() => expect(screen.getByTestId("candidate-alert")).toHaveTextContent("already used, declined or has expired"));
  });

  it("declines a candidate", async () => {
    const api = mockApi({
      ...base(),
      "POST /api/v1/metadata/candidates/c1/decline": { body: { candidate: candidateView({ status: "DECLINED" }), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Decline" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c1/decline")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/c1/decline")[0]!.headers.get("Idempotency-Key")).toBeTruthy();
    expect(await screen.findByTestId("candidate-notice")).toHaveTextContent("declined");
  });

  it("shows provider-sourced fields subtly on the detail page", async () => {
    const work = workDetail({ description: "A glass orchard.", field_provenance: { description: provEntry({ source: "PROVIDER", provider: "openlibrary", user_confirmed: false, evidence: "blurb" }) } });
    mockApi({ ...base(work), "GET /api/v1/metadata/candidates": { body: candidatePage([]) } });
    renderApp("/works/w1?tab=metadata");
    const note = await screen.findByTestId("provenance");
    expect(note).toHaveTextContent("Description Source · Open Library, not yet confirmed (blurb)");
  });

  it("a blocked release.identifiers row is not locked and has no dead overwrite box", async () => {
    const c = candidateView({
      matched_work_id: null,
      matched_release_id: "r1",
      candidate_kind: "WORK_AND_RELEASE",
      suggested: { "release.identifiers": suggestedField([{ scheme: "ISBN_13", value: "9780000000033" }], "EXACT_IDENTIFIER") },
      confidence_category: "EXACT_IDENTIFIER",
    });
    mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: releaseDetail({ identifiers: [identifierView()] }) },
      "GET /api/v1/works/w1": { body: workDetail() },
      "GET /api/v1/metadata/candidates": { body: candidatePage([c]) },
    });
    renderApp("/releases/r1?tab=metadata");
    const card = await screen.findByTestId("candidate-card");
    const row = card.querySelector('[data-field="release.identifiers"]') as HTMLElement;
    expect(within(row).getByText("Added when you create a new entry from this suggestion.")).toBeInTheDocument();
    expect(within(row).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(within(row).queryByTestId("locked")).not.toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Choose fields to accept" })).toBeDisabled();
  });

  it("applies release-level fields to a Release candidate with the release revision", async () => {
    const c = candidateView({
      matched_work_id: null,
      matched_release_id: "r1",
      candidate_kind: "WORK_AND_RELEASE",
      suggested: { "release.publisher_or_studio": suggestedField("Harbor House", "EXACT_IDENTIFIER") },
      confidence_category: "EXACT_IDENTIFIER",
    });
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: releaseDetail({ revision: 4 }) },
      "GET /api/v1/works/w1": { body: workDetail() },
      "GET /api/v1/metadata/candidates": { body: candidatePage([c]) },
      "POST /api/v1/metadata/candidates/c1/accept": acceptOk({ applied: ["release.publisher_or_studio"], work: null, release: releaseDetail({ revision: 5 }) }),
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Accept 1 field" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/c1/accept")[0]!.body).toEqual({
      fields: ["release.publisher_or_studio"],
      overwrite_confirmed: false,
      expected_release_revision: 4,
      work_id: "w1",
    });
  });
});

describe("Find metadata (enrich)", () => {
  const original = { ...POLL };
  beforeEach(() => Object.assign(POLL, { base: 5, cap: 10, maxMs: 5000, sharedRefresh: 20 }));
  afterEach(() => {
    Object.assign(POLL, original);
    vi.unstubAllGlobals();
  });

  it("reuses a lost-response key and cancels polling when the Work changes", async () => {
    vi.useFakeTimers();
    try {
      const route = "POST /api/v1/works/w1/enrich";
      const api = mockApi({ [route]: () => { throw new TypeError("Connection lost"); } });
      const client = new QueryClient();
      const wrapper = ({ children }: PropsWithChildren) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
      const hook = renderHook(({ id }) => useEnrich(id), { initialProps: { id: "w1" }, wrapper });
      await act(() => hook.result.current.start());
      expect(hook.result.current.state.phase).toBe("error");
      api.set(route, { body: { job: jobView(), created: true, warnings: [] } });
      await act(() => hook.result.current.start());
      const keys = api.callsTo(route).map((call) => call.headers.get("Idempotency-Key"));
      expect(keys).toHaveLength(2);
      expect(keys[0]).toBeTruthy();
      expect(keys[1]).toBe(keys[0]);
      expect(hook.result.current.state.phase).toBe("running");
      hook.rerender({ id: "w2" });
      expect(hook.result.current.state.phase).toBe("idle");
      await act(() => vi.advanceTimersByTimeAsync(POLL.maxMs));
      expect(api.callsTo("GET /api/v1/jobs/j1")).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("queues the job, polls until it finishes, then refreshes the candidates", async () => {
    let polls = 0;
    const api = mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": { status: 202, headers: { Location: "/api/v1/jobs/j1" }, body: { job: jobView(), created: true, warnings: [] } },
      "GET /api/v1/jobs/j1": () => {
        polls += 1;
        return { body: polls < 3 ? jobView({ state: "RUNNING", attempts: 1 }) : jobView({ state: "SUCCEEDED", result: { work_id: "w1", candidate_ids: ["c1"], providers: ["openlibrary"], failures: [] } }) };
      },
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await screen.findByText(/No open suggestions/);
    const before = api.callsTo("GET /api/v1/metadata/candidates").length;
    api.set("GET /api/v1/metadata/candidates", { body: candidatePage([candidateView()]) });
    await user.click(screen.getByRole("button", { name: "Find metadata" }));
    expect(await screen.findByTestId("enrich-done")).toHaveTextContent("Found 1 suggestion");
    expect(polls).toBe(3);
    expect(api.callsTo("POST /api/v1/works/w1/enrich")[0]!.headers.get("Idempotency-Key")).toBeTruthy();
    expect(api.callsTo("GET /api/v1/metadata/candidates").length).toBeGreaterThan(before);
    expect(await screen.findByTestId("candidate-card")).toBeInTheDocument();
  });

  it("503 none_enabled says enrichment is optional and never blocks editing", async () => {
    mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": apiError(503, "PROVIDER_UNAVAILABLE", "No provider.", { reason: "none_enabled", failures: [] }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Find metadata" }));
    const error = await screen.findByTestId("enrich-error");
    expect(error).toHaveTextContent(/optional/);
    // Where the switch really is (an admin): Settings, not the server configuration.
    expect(error).toHaveTextContent("You can switch one on in Settings → Metadata sources.");
    expect(error).not.toHaveTextContent("server configuration");
    expect(within(error).getByRole("link", { name: "Settings → Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
    expect(screen.getByRole("button", { name: "Edit work" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Find metadata" })).toBeEnabled();

    await user.click(within(error).getByRole("link", { name: "Settings → Metadata sources" }));
    expect(await screen.findByRole("tab", { name: "Metadata & AI", selected: true })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Metadata sources" })).toBeVisible();
  });

  it("someone else's active lookup (created: false, job not readable) is not an error: it refreshes the candidates", async () => {
    const api = mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": { status: 202, body: { job: jobView({ state: "RUNNING" }), created: false, warnings: [] } },
      "GET /api/v1/jobs/j1": apiError(404, "NOT_FOUND", "Job not found.", { resource_type: "job" }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await screen.findByText(/No open suggestions/);
    const before = api.callsTo("GET /api/v1/metadata/candidates").length;
    api.set("GET /api/v1/metadata/candidates", { body: candidatePage([candidateView()]) });
    await user.click(screen.getByRole("button", { name: "Find metadata" }));
    expect(await screen.findByTestId("enrich-shared")).toHaveTextContent("Someone else is already looking up metadata");
    expect(screen.queryByTestId("enrich-error")).not.toBeInTheDocument();
    expect(await screen.findByTestId("candidate-card")).toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/metadata/candidates").length).toBeGreaterThan(before);
    expect(api.callsTo("GET /api/v1/jobs/j1")).toHaveLength(1); // no further polling of an unreadable job
    expect(screen.getByRole("button", { name: "Find metadata" })).toBeEnabled();
  });

  it("a 404 for a job this press created is still an error", async () => {
    mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": { status: 202, body: { job: jobView(), created: true, warnings: [] } },
      "GET /api/v1/jobs/j1": apiError(404, "NOT_FOUND", "Job not found.", { resource_type: "job" }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Find metadata" }));
    expect(await screen.findByTestId("enrich-error")).toHaveTextContent("Job not found.");
  });

  it("a key TMDB refused fails the job at once; the page says so and links to Settings", async () => {
    mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": { status: 202, body: { job: jobView(), created: true, warnings: [] } },
      // As the server stores it: the runner prefixes the exception class.
      "GET /api/v1/jobs/j1": { body: jobView({ state: "FAILED", attempts: 1, last_error: "PermanentJobError: invalid_credentials: tmdb refused the API key" }) },
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Find metadata" }));
    const error = await screen.findByTestId("enrich-error");
    expect(error).toHaveTextContent("TMDB refused the API key. Check it in Settings → Metadata sources.");
    expect(error).not.toHaveTextContent(/did not answer|PermanentJobError/);
    expect(within(error).getByRole("link", { name: "Settings → Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
  });

  it("a finished lookup where TMDB refused the key (another provider answered) says so", async () => {
    mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": { status: 202, body: { job: jobView(), created: true, warnings: [] } },
      "GET /api/v1/jobs/j1": {
        body: jobView({ state: "SUCCEEDED", result: { work_id: "w1", candidate_ids: [], providers: ["openlibrary", "tmdb"], failures: [{ provider: "tmdb", reason: "invalid_credentials" }] } }),
      },
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Find metadata" }));
    const done = await screen.findByTestId("enrich-done");
    expect(done).toHaveTextContent("TMDB refused the API key. Check it in Settings → Metadata sources.");
    expect(done).not.toHaveTextContent("did not answer");
  });

  it("reports a failed job", async () => {
    mockApi({
      ...base(),
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/works/w1/enrich": { status: 202, body: { job: jobView(), created: true, warnings: [] } },
      "GET /api/v1/jobs/j1": { body: jobView({ state: "FAILED", last_error: "every provider call failed" }) },
    });
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Find metadata" }));
    expect(await screen.findByTestId("enrich-error")).toHaveTextContent("every provider call failed");
  });
});

describe("manual metadata search", () => {
  afterEach(() => vi.unstubAllGlobals());

  const open = async () => {
    const user = userEvent.setup();
    renderApp("/works/w1?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Search by title" }));
    return user;
  };
  const noCandidates = { "GET /api/v1/metadata/candidates": { body: candidatePage([]) } };

  it("searches with the form fields and shows results plus partial-failure warnings", async () => {
    const hit = candidateView({ id: "c9", matched_work_id: null, suggested: { "work.description": suggestedField("Search hit blurb.") } });
    const api = mockApi({
      ...base(),
      ...noCandidates,
      "POST /api/v1/metadata/search": {
        body: { candidates: [hit], providers: ["openlibrary"], warnings: [{ code: "PROVIDER_UNAVAILABLE", message: "google_books: the provider did not answer in time", details: {} }] },
      },
      "POST /api/v1/metadata/candidates/c9/accept": acceptOk(),
    });
    const user = await open();
    await user.clear(screen.getByLabelText("Year"));
    await user.type(screen.getByLabelText("Year"), "1993");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/google_books: the provider did not answer in time/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/metadata/search")[0]!.body).toEqual({ query: "The Lantern Keeper", type: "BOOK", creator: "Mira Example", year: 1993, limit: 10 });
    const card = await screen.findByTestId("candidate-card");
    // An unmatched search result is applied to this Work: work_id travels with the accept.
    await user.click(within(card).getByRole("button", { name: /Accept/ }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c9/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/c9/accept")[0]!.body).toMatchObject({ work_id: "w1", expected_work_revision: 2 });
  });

  it.each([
    ["Accept", "accept", acceptOk()],
    ["Decline", "decline", { body: { candidate: candidateView({ id: "c9", status: "DECLINED" }), warnings: [] } }],
  ])("a search result leaves the list once decided (%s)", async (button, route, reply) => {
    const hit = candidateView({ id: "c9", matched_work_id: null, suggested: { "work.description": suggestedField("Search hit blurb.") } });
    const api = mockApi({
      ...base(),
      ...noCandidates,
      "POST /api/v1/metadata/search": { body: { candidates: [hit], providers: ["openlibrary"], warnings: [] } },
      [`POST /api/v1/metadata/candidates/c9/${route}`]: reply,
    });
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Search" }));
    const card = await screen.findByTestId("candidate-card");
    await user.click(within(card).getByRole("button", { name: new RegExp(`^${button}`) }));
    await waitFor(() => expect(screen.queryByTestId("candidate-card")).not.toBeInTheDocument());
    expect(screen.getByTestId("search-results")).toHaveTextContent("No matching suggestions left.");
    expect(api.callsTo(`POST /api/v1/metadata/candidates/c9/${route}`)).toHaveLength(1);
  });

  it("on a multi-Work Release the user picks which Work an unmatched search result applies to", async () => {
    const content = (id: string, title: string, sequence: number): ReturnType<typeof releaseDetail>["contents"][number] => ({
      work: { id, type: "BOOK", title }, sequence, content_role: "MAIN", notes: null, all_seasons_known: null, season_coverage: [], coverage_label: null,
    });
    const hit = candidateView({ id: "c9", matched_work_id: null, suggested: { "work.description": suggestedField("Second story blurb.") } });
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/releases/r1": { body: releaseDetail({ contents: [content("w1", "The Lantern Keeper", 1), content("w2", "The Second Story", 2)] }) },
      "GET /api/v1/works/w1": { body: workDetail() },
      "GET /api/v1/works/w2": { body: workDetail({ id: "w2", title: "The Second Story", revision: 7 }) },
      "GET /api/v1/metadata/candidates": { body: candidatePage([]) },
      "POST /api/v1/metadata/search": { body: { candidates: [hit], providers: ["openlibrary"], warnings: [] } },
      "POST /api/v1/metadata/candidates/c9/accept": acceptOk(),
    });
    const user = userEvent.setup();
    renderApp("/releases/r1?tab=metadata");
    const pick = await screen.findByLabelText("Apply search suggestions to");
    expect(pick).toHaveValue("w1");
    await user.selectOptions(pick, "w2");
    await user.click(screen.getByRole("button", { name: "Search by title" }));
    expect(screen.getByLabelText("Title")).toHaveValue("The Second Story"); // the search starts from the chosen Work
    await user.click(screen.getByRole("button", { name: "Search" }));
    const card = await screen.findByTestId("candidate-card");
    await user.click(await within(card).findByRole("button", { name: "Accept 1 field" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/metadata/candidates/c9/accept")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/metadata/candidates/c9/accept")[0]!.body).toMatchObject({ work_id: "w2", expected_work_revision: 7 });
  });

  it("a single-Work Release shows no Work picker", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/releases/r1": { body: releaseDetail() }, ...noCandidates });
    renderApp("/releases/r1?tab=metadata");
    await screen.findByRole("button", { name: "Search by title" });
    expect(screen.queryByLabelText("Apply search suggestions to")).not.toBeInTheDocument();
  });

  it("503 PROVIDER_UNAVAILABLE shows retry-after; 429 shows a rate-limit message", async () => {
    const api = mockApi({
      ...base(),
      ...noCandidates,
      "POST /api/v1/metadata/search": { status: 503, headers: { "Retry-After": "30" }, body: { error: { code: "PROVIDER_UNAVAILABLE", message: "down", details: { reason: "all_failed", failures: [] }, hint: null, request_id: "r" } } },
    });
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/did not answer; try again in about 30 seconds/)).toBeInTheDocument();
    api.set("POST /api/v1/metadata/search", { status: 429, headers: { "Retry-After": "12" }, body: { error: { code: "RATE_LIMITED", message: "slow", details: {}, hint: null, request_id: "r" } } });
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/Too many lookups just now. Try again in about 12 seconds/)).toBeInTheDocument();
  });

  it("503 invalid_credentials: TMDB refused the key, not 'did not answer', with a link to fix it", async () => {
    mockApi({
      ...base(),
      ...noCandidates,
      "POST /api/v1/metadata/search": apiError(503, "PROVIDER_UNAVAILABLE", "The Movie Database (TMDB) refused the API key. Check it in Settings, Metadata sources.", {
        reason: "invalid_credentials",
        failures: [{ provider: "tmdb", reason: "invalid_credentials" }],
      }),
    });
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Search" }));
    const notice = await screen.findByTestId("key-rejected");
    expect(notice).toHaveTextContent("TMDB refused the API key. Check it in Settings → Metadata sources.");
    expect(within(notice).getByRole("link", { name: "Settings → Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
    expect(screen.queryByText(/did not answer/)).not.toBeInTheDocument();
  });

  it("a partial result where TMDB refused the key says so next to the other provider's results", async () => {
    mockApi({
      ...base(),
      ...noCandidates,
      "POST /api/v1/metadata/search": {
        body: { candidates: [], providers: ["openlibrary", "tmdb"], warnings: [{ code: "PROVIDER_UNAVAILABLE", message: "tmdb: The Movie Database (TMDB) refused the API key (401)", details: { provider: "tmdb", reason: "invalid_credentials" } }] },
      },
    });
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Search" }));
    const results = await screen.findByTestId("search-results");
    expect(results).toHaveTextContent("TMDB refused the API key. Check it in Settings → Metadata sources.");
    expect(results).not.toHaveTextContent("(401)");
  });

  it("503 none_enabled explains that lookup is optional", async () => {
    mockApi({
      ...base(),
      ...noCandidates,
      "POST /api/v1/metadata/search": apiError(503, "PROVIDER_UNAVAILABLE", "none", { reason: "none_enabled", failures: [] }),
    });
    const user = await open();
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/No metadata provider is turned on/)).toBeInTheDocument();
  });
});

describe("About data sources", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("lists the TMDB notice and Open Library attribution and is linked from the footer", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/search": { body: { items: [], total: 0, limit: 50, offset: 0 } } });
    const user = userEvent.setup();
    renderApp("/library");
    await openMore(user);
    await user.click(screen.getByRole("link", { name: "About data sources" }));
    expect(await screen.findByRole("heading", { name: "About data sources" })).toBeInTheDocument();
    expect(screen.getByText("This product uses the TMDB API but is not endorsed or certified by TMDB.")).toBeInTheDocument();
    expect(screen.getByText("Data from Open Library (openlibrary.org)")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "themoviedb.org" })).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("shows the unmodified TMDB logo, linked to TMDB and smaller than the page heading", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/search": { body: { items: [], total: 0, limit: 50, offset: 0 } } });
    const user = userEvent.setup();
    renderApp("/library");
    await openMore(user);
    await user.click(screen.getByRole("link", { name: "About data sources" }));
    const logo = await screen.findByRole("img", { name: "TMDB" });
    expect(logo).toHaveAttribute("src", "/attribution/tmdb-alt-short-blue.svg");
    expect(logo.closest("a")).toHaveAttribute("href", "https://www.themoviedb.org/");
    // Height only, so the file's aspect ratio is kept; 1rem is below the 1.875rem heading.
    expect(logo).toHaveClass("h-4", "w-auto");
    expect(screen.getByRole("heading", { name: "About data sources" })).toHaveClass("text-3xl");
    expect(screen.queryByRole("img", { name: /open library/i })).not.toBeInTheDocument();
  });
});
