import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { apiError, loggedIn, mockApi, renderApp } from "./helpers";
import { page, workDetail } from "./fixtures";
import { ADA, BEN, CLEO, activityMe, entry, personActivityHandler, profilesAll, session, sessionResponse, summary } from "./fixtures-activity";
import { localToday } from "@/features/activity/model";

beforeEach(() => localStorage.clear());
afterEach(() => localStorage.clear());

const workRoutes = (activity: unknown[], over: Record<string, unknown> = {}) => ({
  ...loggedIn,
  "GET /api/v1/auth/me": { body: activityMe() },
  "GET /api/v1/works/w1": { body: { ...workDetail(over), activity } },
});

const panel = () => screen.getByRole("region", { name: "Reading" });

describe("profile switch and the Activity page", () => {
  const sessions = {
    p1: { person: ADA, items: [session({ id: "a1", work: { id: "w1", type: "BOOK", title: "Ada's Book" } })] },
    p2: { person: BEN, items: [session({ id: "b1", person: BEN, work: { id: "w2", type: "BOOK", title: "Ben's Book" } })] },
    p3: { person: CLEO, permission: "view" as const, items: [session({ id: "c1", person: CLEO, can_edit: false, work: { id: "w3", type: "BOOK", title: "Cleo's Book" } })] },
  };

  it("defaults to the linked person, switches, keeps histories separate and remembers the choice", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/people/p1/activity": personActivityHandler(sessions), "GET /api/v1/people/p2/activity": personActivityHandler(sessions), "GET /api/v1/people/p3/activity": personActivityHandler(sessions) });
    const user = userEvent.setup();
    const { unmount } = renderApp("/activity");
    const pills = await screen.findByRole("group", { name: "Whose activity" });
    expect(within(pills).getByRole("button", { name: "Ada" })).toHaveAttribute("aria-pressed", "true");
    // Only the permitted profiles (plus the household view) are offered.
    expect(within(pills).getAllByRole("button").map((o) => o.textContent)).toEqual(["Everyone (household)", "Ada", "Ben", "Cleo (view only)"]);
    expect((await screen.findAllByText("Ada's Book")).length).toBeGreaterThan(0);
    expect(screen.queryByText("Ben's Book")).not.toBeInTheDocument();

    await user.click(within(pills).getByRole("button", { name: "Ben" }));
    expect((await screen.findAllByText("Ben's Book")).length).toBeGreaterThan(0);
    expect(screen.queryByText("Ada's Book")).not.toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/people/p2/activity").length).toBeGreaterThan(0);
    unmount();

    // Remembered for this user.
    renderApp("/activity");
    expect(await screen.findByRole("button", { name: "Ben", pressed: true })).toBeVisible();
    expect((await screen.findAllByText("Ben's Book")).length).toBeGreaterThan(0);
  });

  it("opens the requested Activity panel and switches panels with accessible counts", async () => {
    const stats = summary({
      current: { reading: 1, watching: 0, paused: 1, want_to_read: 1, plan_to_watch: 0 },
      completed_this_year: { read: 1, watch: 0 },
    });
    const items = [
      session({ id: "reading" }),
      session({ id: "paused", state: "PAUSED" }),
      session({ id: "planned", state: "WANT_TO_READ" }),
      session({ id: "done", state: "COMPLETED", completed_on: "2026-06-15", is_current: false }),
    ];
    const handler = personActivityHandler({ p1: { person: ADA, items } });
    mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe() },
      "GET /api/v1/people/p1/activity": (call) => {
        const response = handler(call);
        return { ...response, body: { ...(response.body as object), summary: stats } };
      },
    });
    const user = userEvent.setup();
    renderApp("/activity?person=p1&tab=up_next");

    const planned = await screen.findByRole("tab", { name: "Up next 1", selected: true });
    expect(await screen.findByRole("list", { name: "Planned" })).toBeVisible();
    expect(screen.queryByRole("list", { name: "In progress" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Summary")).toHaveTextContent("1 paused");
    await user.click(planned);
    await user.keyboard("{ArrowRight}");
    expect(await screen.findByRole("list", { name: "Completed in 2026" })).toBeVisible();
    expect(screen.getByRole("tab", { name: "Done in 2026 1", selected: true })).toHaveFocus();
    await user.click(screen.getByRole("tab", { name: "Timeline 4" }));
    expect(within(screen.getByRole("list", { name: "Timeline" })).getAllByRole("listitem")).toHaveLength(4);
    await user.click(screen.getByRole("tab", { name: "In progress 2" }));
    expect(within(screen.getByRole("list", { name: "In progress" })).getAllByRole("listitem")).toHaveLength(2);
  });

  it("view-only profiles show history without any write control", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/people/p3/activity": personActivityHandler(sessions) });
    renderApp("/activity?person=p3");
    expect((await screen.findAllByText("Cleo's Book")).length).toBeGreaterThan(0);
    expect(screen.getByText(/can see Cleo's activity but not change it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Mark finished/ })).not.toBeInTheDocument();
  });

  it("the household view lists every permitted person by name and nobody else", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/people/p1/activity": personActivityHandler(sessions), "GET /api/v1/people/p2/activity": personActivityHandler(sessions), "GET /api/v1/people/p3/activity": personActivityHandler(sessions) });
    const user = userEvent.setup();
    renderApp("/activity");
    await user.click(await screen.findByRole("button", { name: "Everyone (household)" }));
    const household = await screen.findByRole("list", { name: "Household" });
    expect(within(household).getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(["Ada", "Ben", "Cleo"]);
    expect(await within(household).findByRole("link", { name: "Ben's Book" })).toBeVisible();
    const asked = new Set(api.calls.filter((c) => c.path.startsWith("/api/v1/people/")).map((c) => c.path));
    expect([...asked].sort()).toEqual(["/api/v1/people/p1/activity", "/api/v1/people/p2/activity", "/api/v1/people/p3/activity"]);
  });

  it("an unknown or ungranted ?person= is ignored in favour of the linked person", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe([profilesAll[0]!]) }, "GET /api/v1/people/p1/activity": personActivityHandler(sessions) });
    renderApp("/activity?person=p9");
    expect((await screen.findAllByText("Ada's Book")).length).toBeGreaterThan(0);
    const pills = screen.getByRole("group", { name: "Whose activity" });
    expect(within(pills).getAllByRole("button")).toHaveLength(2);
    expect(within(pills).getByRole("button", { name: "Ada", pressed: true })).toBeVisible();
    expect(api.calls.some((c) => c.path.includes("p9"))).toBe(false);
  });

  it("offers inactive people the user is granted, labelled and read-only, and never ungranted ones (A18)", async () => {
    const DORA = { id: "p4", display_name: "Dora" };
    const person = (id: string, display_name: string, is_active: boolean, permission: string | null) => ({ id, display_name, notes: null, is_active, linked_user: null, permission, can_act_for: permission === "edit" });
    const withDora = { ...sessions, p4: { person: DORA, permission: "edit" as const, items: [session({ id: "d1", person: DORA, state: "READING", can_edit: true, allowed_transitions: ["PAUSED", "COMPLETED", "DID_NOT_FINISH"], work: { id: "w4", type: "BOOK", title: "Dora's Book" } })] } };
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe() },
      "GET /api/v1/people": {
        body: page([person("p1", "Ada", true, "edit"), person("p2", "Ben", true, "edit"), person("p3", "Cleo", true, "view"), person("p4", "Dora", false, "edit"), person("p5", "Eve", false, null)]),
      },
      "GET /api/v1/people/p1/activity": personActivityHandler(withDora),
      "GET /api/v1/people/p4/activity": personActivityHandler(withDora),
    });
    const user = userEvent.setup();
    renderApp("/activity");
    const pills = await screen.findByRole("group", { name: "Whose activity" });
    await waitFor(() => expect(within(pills).getAllByRole("button").map((o) => o.textContent)).toEqual(["Everyone (household)", "Ada", "Ben", "Cleo (view only)", "Dora (inactive)"]));
    expect(api.callsTo("GET /api/v1/people")[0]!.query.get("include_inactive")).toBe("true");
    await user.click(within(pills).getByRole("button", { name: "Dora (inactive)" }));
    expect((await screen.findAllByText("Dora's Book")).length).toBeGreaterThan(0);
    expect(screen.getByText(/Dora is inactive/)).toBeInTheDocument();
    // can_edit is true on the session, but an inactive person takes no edits: no write controls.
    expect(screen.queryByRole("button", { name: /Mark finished|Pause|Did not finish/ })).not.toBeInTheDocument();
    expect(api.calls.some((c) => c.path.includes("p5"))).toBe(false);
  });

  it("a 403 on a person's activity says it is not shared", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/people/p1/activity": apiError(403, "PROFILE_FORBIDDEN", "No.") });
    renderApp("/activity");
    expect(await screen.findByText("This person's activity is not shared with you.")).toBeInTheDocument();
  });
});

describe("Work page activity", () => {
  it("one click marks finished with only the state: no date is sent", async () => {
    const api = mockApi({ ...workRoutes([entry(session())]), "PATCH /api/v1/activity-sessions/s1": { body: sessionResponse({ state: "COMPLETED", allowed_transitions: [], revision: 2 }) } });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await screen.findByRole("region", { name: "Reading" });
    // Exactly the allowed transitions, nothing else.
    const buttons = within(panel()).getAllByRole("button").map((b) => b.textContent);
    expect(buttons).toEqual(["Pause", "Mark finished", "Did not finish"]);
    await user.click(within(panel()).getByRole("button", { name: "Mark finished: The Lantern Keeper (Ada)" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/activity-sessions/s1")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/activity-sessions/s1")[0]!;
    expect(patch.body).toEqual({ state: "COMPLETED" });
    expect(patch.headers.get("If-Match")).toBe('"1"');
    expect(patch.headers.get("Idempotency-Key")).toBeTruthy();
    expect(await screen.findByText(/No finish date was recorded/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add the date" })).toHaveAttribute("href", "/activity/sessions/s1");
  });

  it("offers only the server's allowed_transitions, and nothing when the session is not editable", async () => {
    mockApi(workRoutes([entry(session({ state: "PAUSED", allowed_transitions: ["READING"] })), entry(session({ id: "s2", person: CLEO, can_edit: false }), { person: CLEO, permission: "view" })]));
    renderApp("/works/w1");
    await screen.findByRole("region", { name: "Reading" });
    expect(within(panel()).getByRole("button", { name: /^Resume reading/ })).toBeInTheDocument();
    expect(within(panel()).queryByRole("button", { name: /Mark finished/ })).not.toBeInTheDocument();
    const cleo = within(panel()).getByRole("listitem", { name: /Cleo/ });
    expect(within(cleo).queryAllByRole("button")).toEqual([]);
    expect(within(cleo).getByRole("link", { name: /^Details/ })).toBeInTheDocument();
  });

  it("an inactive person's card is labelled and offers no action buttons (A18)", async () => {
    const DORA = { id: "p4", display_name: "Dora" };
    mockApi(workRoutes([entry(session({ id: "d1", person: DORA, state: "READING", can_edit: false, allowed_transitions: ["PAUSED", "COMPLETED", "DID_NOT_FINISH"] }), { person: DORA, is_active: false })]));
    renderApp("/works/w1");
    await screen.findByRole("region", { name: "Reading" });
    const dora = within(panel()).getByRole("listitem", { name: /Dora/ });
    expect(within(dora).getByText("(inactive)")).toBeInTheDocument();
    expect(within(dora).queryAllByRole("button")).toEqual([]);
  });

  it("Read again creates a new session once the last one is terminal", async () => {
    const done = session({ state: "COMPLETED", completed_on: "2026-06-15", allowed_transitions: [] });
    const api = mockApi({ ...workRoutes([entry(done, { completed_count: 1, last_completed_on: "2026-06-15" })]), "POST /api/v1/activity-sessions": { status: 201, body: sessionResponse({ id: "s2", state: "READING" }) } });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Read again: The Lantern Keeper (Ada)" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/activity-sessions")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/activity-sessions")[0]!.body).toEqual({ person_id: "p1", work_id: "w1", state: "READING" });
    expect(api.callsTo("PATCH /api/v1/activity-sessions/s1")).toHaveLength(0);
  });

  it("logs an unowned title in one click for the chosen profile, with no date", async () => {
    const api = mockApi({
      ...workRoutes([], { releases: [], holdings: [], owned_holding_count: 0 }),
      "POST /api/v1/activity-sessions": { status: 201, body: sessionResponse({ id: "s9", person: BEN, state: "COMPLETED", allowed_transitions: [] }) },
    });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.selectOptions(await screen.findByLabelText("Logging for"), "p2");
    // Only editable profiles can be logged for (Cleo is view-only).
    expect(within(screen.getByLabelText("Logging for")).getAllByRole("option").map((o) => o.textContent)).toEqual(["Ada", "Ben"]);
    expect(screen.getByText(/Nothing logged for Ben yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Already read it" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/activity-sessions")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/activity-sessions")[0]!.body).toEqual({ person_id: "p2", work_id: "w1", state: "COMPLETED" });
  });

  it("the dated log form sends only what was filled in, with Today as an explicit shortcut", async () => {
    const api = mockApi({ ...workRoutes([]), "POST /api/v1/activity-sessions": { status: 201, body: sessionResponse({ state: "COMPLETED" }) } });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Log with dates or a copy" }));
    const form = screen.getByRole("form", { name: "Log for Ada" });
    expect(within(form).getByLabelText("Finished on")).toHaveValue(""); // never defaults to today
    await user.click(within(form).getByRole("button", { name: "Finished on: today" }));
    await user.selectOptions(within(form).getByLabelText("Which copy or edition (optional)"), "h:h1");
    await user.click(within(form).getByRole("button", { name: "Log it" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/activity-sessions")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/activity-sessions")[0]!.body).toEqual({ person_id: "p1", work_id: "w1", state: "COMPLETED", completed_on: localToday(), holding_id: "h1" });
  });

  it("409 ACTIVE_SESSION_EXISTS offers to open that session", async () => {
    mockApi({
      ...workRoutes([]),
      "POST /api/v1/activity-sessions": apiError(409, "ACTIVE_SESSION_EXISTS", "Ada already has an open session for this Work.", { session_id: "s7", state: "READING", revision: 1 }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Start reading" }));
    expect(await screen.findByText(/already has an open session/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open that session" })).toHaveAttribute("href", "/activity/sessions/s7");
  });

  describe("a terminal log that meets an open session (A7)", () => {
    const conflict = apiError(409, "ACTIVE_SESSION_EXISTS", "Ada already has an open session for this Work.", { session_id: "s7", state: "READING", revision: 3, person_id: "p1", work_id: "w1" });

    it("offers both ways on, and 'Mark the open session finished' PATCHes it with If-Match", async () => {
      const api = mockApi({
        ...workRoutes([]),
        "POST /api/v1/activity-sessions": conflict,
        "PATCH /api/v1/activity-sessions/s7": { body: sessionResponse({ id: "s7", state: "COMPLETED", completed_on: "2026-11-02", allowed_transitions: [], revision: 4 }) },
      });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("button", { name: "Log with dates or a copy" }));
      const form = screen.getByRole("form", { name: "Log for Ada" });
      await user.type(within(form).getByLabelText("Finished on"), "2026-11-02");
      await user.click(within(form).getByRole("button", { name: "Log it" }));
      expect(await screen.findByText(/already has an open session/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Log a separate past read" })).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Mark the open session finished" }));
      await waitFor(() => expect(api.callsTo("PATCH /api/v1/activity-sessions/s7")).toHaveLength(1));
      const patch = api.callsTo("PATCH /api/v1/activity-sessions/s7")[0]!;
      expect(patch.body).toEqual({ state: "COMPLETED", completed_on: "2026-11-02" });
      expect(patch.headers.get("If-Match")).toBe('"3"');
      expect(api.callsTo("POST /api/v1/activity-sessions")).toHaveLength(1); // no second create
      expect(await screen.findByText(/Saved for Ada/)).toBeInTheDocument();
    });

    it("offers only the separate past log when the open session is only planned and the move is illegal", async () => {
      const planned = apiError(409, "ACTIVE_SESSION_EXISTS", "Ada already has an open session for this Work.", { session_id: "s7", state: "WANT_TO_READ", revision: 3, person_id: "p1", work_id: "w1" });
      const api = mockApi({ ...workRoutes([]), "POST /api/v1/activity-sessions": planned });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("button", { name: "Log with dates or a copy" }));
      const form = screen.getByRole("form", { name: "Log for Ada" });
      await user.selectOptions(within(form).getByLabelText("Status"), "DID_NOT_FINISH");
      await user.click(within(form).getByRole("button", { name: "Log it" }));
      expect(await screen.findByText(/only planned/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Log a separate past read" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /End the open session|open session finished/ })).not.toBeInTheDocument();
      expect(api.calls.some((c) => c.method === "PATCH")).toBe(false);
    });

    it("'Log a separate past read' resends the create with alongside_open and a new key", async () => {
      let posts = 0;
      const api = mockApi({
        ...workRoutes([]),
        "POST /api/v1/activity-sessions": () => (++posts === 1 ? conflict : { status: 201, body: sessionResponse({ id: "s8", state: "COMPLETED", is_current: false, allowed_transitions: [] }) }),
      });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("button", { name: "Already read it" }));
      await user.click(await screen.findByRole("button", { name: "Log a separate past read" }));
      await waitFor(() => expect(api.callsTo("POST /api/v1/activity-sessions")).toHaveLength(2));
      const [first, second] = api.callsTo("POST /api/v1/activity-sessions");
      expect(first!.body).toEqual({ person_id: "p1", work_id: "w1", state: "COMPLETED" });
      expect(second!.body).toEqual({ person_id: "p1", work_id: "w1", state: "COMPLETED", alongside_open: true });
      expect(second!.headers.get("Idempotency-Key")).not.toBe(first!.headers.get("Idempotency-Key"));
      expect(api.calls.some((c) => c.method === "PATCH")).toBe(false);
      expect(await screen.findByText(/Saved for Ada/)).toBeInTheDocument();
    });

    it("an open-state log that meets an open session offers no choice", async () => {
      mockApi({ ...workRoutes([]), "POST /api/v1/activity-sessions": conflict });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("button", { name: "Want to read" }));
      expect(await screen.findByText(/already has an open session/)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Log a separate past/ })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /open session finished/ })).not.toBeInTheDocument();
    });
  });

  it("a revision conflict reloads the Work and says so", async () => {
    const api = mockApi({ ...workRoutes([entry(session())]), "PATCH /api/v1/activity-sessions/s1": apiError(409, "REVISION_CONFLICT", "Stale.", { current_revision: 2 }) });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: /^Pause/ }));
    expect(await screen.findByText(/changed elsewhere/)).toBeInTheDocument();
    await waitFor(() => expect(api.callsTo("GET /api/v1/works/w1").length).toBeGreaterThan(1));
  });

  it("TV is worded at series level and never mentions episodes", async () => {
    const tv = session({ work: { id: "w1", type: "TV_SERIES", title: "Harbour Lights" }, activity_type: "WATCH", tracking_level: "SERIES", state: "COMPLETED", allowed_transitions: [] });
    const watching = session({ id: "s2", person: BEN, work: { id: "w1", type: "TV_SERIES", title: "Harbour Lights" }, activity_type: "WATCH", tracking_level: "SERIES", state: "WATCHING", allowed_transitions: ["COMPLETED", "STOPPED"] });
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/works/w1": { body: { ...workDetail({ type: "TV_SERIES", title: "Harbour Lights" }), activity: [entry(tv, { activity_type: "WATCH", completed_count: 1 }), entry(watching, { person: BEN, activity_type: "WATCH" })] } } });
    renderApp("/works/w1");
    const region = await screen.findByRole("region", { name: "Watching" });
    expect(within(region).getByText("Watched (whole series)")).toBeInTheDocument();
    expect(within(region).getByText("Watching the series")).toBeInTheDocument();
    expect(within(region).getByRole("button", { name: /^Mark the series watched/ })).toBeInTheDocument();
    expect(within(region).getByRole("button", { name: /^Watch the series again/ })).toBeInTheDocument();
    expect(within(region).getByText(/series as a whole/)).toBeInTheDocument();
    expect(region.textContent).not.toMatch(/episodes? (watched|seen)|all episodes/i);
  });

  it("is hidden without activity:read, and never shows people the server left out", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/works/w1": { body: { ...workDetail(), activity: null } } });
    renderApp("/works/w1");
    expect(await screen.findByRole("heading", { level: 1, name: "The Lantern Keeper" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Reading" })).not.toBeInTheDocument();
  });
});

describe("session page", () => {
  it("corrects the date of a finished session with If-Match and only the changed field", async () => {
    const done = session({ state: "COMPLETED", allowed_transitions: [] });
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe() },
      "GET /api/v1/activity-sessions/s1": { body: done },
      "GET /api/v1/works/w1": { body: { ...workDetail(), activity: [] } },
      "PATCH /api/v1/activity-sessions/s1": { body: sessionResponse({ state: "COMPLETED", completed_on: "2026-06-15", revision: 2, allowed_transitions: [] }) },
    });
    const user = userEvent.setup();
    renderApp("/activity/sessions/s1");
    expect(await screen.findByRole("heading", { level: 1, name: "Ada: Read" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Correct dates or copy" }));
    const sheet = await screen.findByRole("dialog", { name: "Edit dates and details" });
    const form = within(sheet).getByRole("form", { name: "Edit dates and details" });
    await user.type(within(form).getByLabelText("Finished on"), "2026-06-15");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/activity-sessions/s1")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/activity-sessions/s1")[0]!;
    expect(patch.body).toEqual({ completed_on: "2026-06-15" });
    expect(patch.headers.get("If-Match")).toBe('"1"');
    await waitFor(() => expect(sheet).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Correct dates or copy" })).toHaveFocus();
  });

  it("shows a server date error on the field", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe() },
      "GET /api/v1/activity-sessions/s1": { body: session({ state: "COMPLETED", allowed_transitions: [] }) },
      "GET /api/v1/works/w1": { body: { ...workDetail(), activity: [] } },
      "PATCH /api/v1/activity-sessions/s1": apiError(422, "VALIDATION_FAILED", "Invalid.", { errors: [{ loc: ["body", "completed_on"], code: "date_in_future", message: "completed_on is in the future." }] }),
    });
    const user = userEvent.setup();
    renderApp("/activity/sessions/s1");
    await user.click(await screen.findByRole("button", { name: "Correct dates or copy" }));
    await user.type(screen.getByLabelText("Finished on"), "2099-01-01");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("completed_on is in the future.")).toBeInTheDocument();
  });

  it("an unviewable session is a plain not-found", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/activity-sessions/s1": apiError(404, "NOT_FOUND", "Not found.") });
    renderApp("/activity/sessions/s1");
    expect(await screen.findByText(/does not exist, or it is not shared with you/)).toBeInTheDocument();
  });
});

describe("library activity filters", () => {
  it("filters by a permitted person's current status", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/search": { body: page([]) } });
    const user = userEvent.setup();
    renderApp("/library");
    await user.click(await screen.findByRole("button", { name: "Filters" }));
    const who = await screen.findByLabelText("Activity of");
    expect(within(who).getAllByRole("option").map((o) => o.textContent)).toEqual(["Anyone or no one", "Ada", "Ben", "Cleo"]);
    await user.selectOptions(who, "p2");
    await user.selectOptions(await screen.findByLabelText("Their status"), "COMPLETED");
    await waitFor(() => {
      const last = api.callsTo("GET /api/v1/search").at(-1)!;
      expect(last.query.get("activity_person_id")).toBe("p2");
      expect(last.query.get("activity_state")).toBe("COMPLETED");
    });
    await user.selectOptions(screen.getByLabelText("Activity of"), "");
    await waitFor(() => {
      const last = api.callsTo("GET /api/v1/search").at(-1)!;
      expect(last.query.get("activity_person_id")).toBeNull();
      expect(last.query.get("activity_state")).toBeNull(); // a status needs a person
    });
  });
});
