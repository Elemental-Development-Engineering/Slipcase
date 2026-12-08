import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { apiError, loggedIn, meBody, mockApi, openMore, renderApp } from "./helpers";
import { op, view } from "./fixtures-proposals";
import type { ProposalOperation, ProposalView } from "@/lib/api/proposals";

const reviewer = { ...loggedIn, "GET /api/v1/auth/me": { body: { ...meBody, effective_scopes: [...meBody.effective_scopes, "proposals:approve"] } } };

const summary = (v: ProposalView) => ({
  id: v.id,
  status: v.status,
  origin: v.origin,
  submitter: v.submitter,
  sponsor: v.sponsor,
  rationale: v.rationale,
  confidence_category: v.confidence_category,
  review_reasons: v.review_reasons,
  commands: v.operations.map((o) => o.command),
  operation_count: v.operations.length,
  stale: v.stale,
  reviewer: null,
  reviewed_at: null,
  created_at: v.created_at,
  updated_at: v.updated_at,
  ui_url: v.ui_url,
});
const listOf = (items: ProposalView[]) => ({ body: { items: items.map(summary), total: items.length, limit: 50, offset: 0 } });

/** The stale case: a person retitled the work after the agent proposed a title and a description. */
const staleOp = (): ProposalOperation =>
  op({
    current_revision: 4,
    stale: true,
    diff: [
      { field: "title", original: "Old title", current: "Person title", proposed: "Agent title" },
      { field: "description", original: null, current: null, proposed: "Agent blurb" },
    ],
    base_revisions: [{ entity_type: "work", id: "w1", revision: 3, current_revision: 4 }],
  });

describe("review UI", () => {
  it("is invisible to non-reviewers, and a direct visit says they lack access", async () => {
    const user = userEvent.setup();
    const api = mockApi(loggedIn);
    renderApp("/review");
    expect(await screen.findByText(/do not have access to review/)).toBeInTheDocument();
    await openMore(user);
    expect(screen.queryByRole("link", { name: /Review/ })).not.toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/proposals")).toHaveLength(0);
  });

  it("a submitter with only proposals:write opens their own proposal from its ui_url and withdraws it (R1-06)", async () => {
    const user = userEvent.setup();
    const submitter = { ...loggedIn, "GET /api/v1/auth/me": { body: { ...meBody, effective_scopes: ["catalog:read", "proposals:write"] } } };
    const own = view([op()], { submitter: { kind: "user", id: "u1", label: "user:ada" }, sponsor: null, can_decide: false, can_withdraw: true });
    const api = mockApi({
      ...submitter,
      "GET /api/v1/proposals/p1": { body: own },
      "POST /api/v1/proposals/p1/withdraw": { body: { ...own, status: "WITHDRAWN", revision: 2, can_withdraw: false, withdrawn_at: "2026-11-08T11:00:00.000Z", warnings: [] } },
    });
    renderApp("/review/p1");
    expect(await screen.findByRole("table", { name: "Change 1 fields" })).toBeInTheDocument();
    expect(screen.queryByText(/do not have access to review/)).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Review queue" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Withdraw" }));
    await user.click(await screen.findByRole("button", { name: "Withdraw proposal" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/withdraw")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/proposals/p1/withdraw")[0]!.headers.get("If-Match")).toBe('"1"');
  });

  it("someone else's proposal shows the server's 404 to a non-reviewer", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: { ...meBody, effective_scopes: ["catalog:read", "proposals:write"] } },
      "GET /api/v1/proposals/p2": apiError(404, "NOT_FOUND", "Not found."),
    });
    renderApp("/review/p2");
    expect(await screen.findByText("That proposal does not exist, or you cannot see it.")).toBeInTheDocument();
  });

  it("lists pending proposals oldest first, with submitter, sponsor, reasons, stale marker and a nav count", async () => {
    const user = userEvent.setup();
    const api = mockApi({ ...reviewer, "GET /api/v1/proposals": listOf([view([staleOp()])]) });
    renderApp("/review");
    const list = await screen.findByRole("list", { name: "Proposals" });
    const row = within(list).getByRole("listitem");
    expect(within(row).getByRole("link", { name: "Edit a title" })).toHaveAttribute("href", "/review/p1");
    expect(row).toHaveTextContent("From malcador (agent), sponsored by ada");
    expect(row).toHaveTextContent("Changes a field a person entered");
    expect(row).toHaveTextContent("Changed since proposed");
    const queue = api.callsTo("GET /api/v1/proposals").find((c) => c.query.get("limit") === "50")!;
    expect(queue.query.get("status")).toBe("PENDING");
    expect(queue.query.get("sort")).toBe("created_at");
    await user.click(await screen.findByRole("button", { name: "More, 1 waiting for review" }));
    expect(screen.getByRole("link", { name: /Review.*1 waiting/ })).toHaveAttribute("href", "/review");
  });

  it("filters by status chips, resets the offset, and asks for all statuses under Everything", async () => {
    const api = mockApi({ ...reviewer, "GET /api/v1/proposals": listOf([view([op()])]) });
    const user = userEvent.setup();
    renderApp("/review?offset=50");
    const chips = within(await screen.findByRole("group", { name: "Proposal status" }));
    expect(chips.getByRole("button", { name: "Waiting for review", pressed: true })).toBeVisible();
    expect(chips.getAllByRole("button")).toHaveLength(5);

    await user.click(chips.getByRole("button", { name: "Approved" }));
    expect(chips.getByRole("button", { name: "Approved", pressed: true })).toBeVisible();
    const lastQuery = () => api.callsTo("GET /api/v1/proposals").filter((call) => call.query.get("limit") === "50").at(-1)?.query;
    await waitFor(() => expect(lastQuery()?.get("status")).toBe("APPROVED"));
    expect(lastQuery()?.get("offset")).toBe("0");
    expect(lastQuery()?.get("sort")).toBe("-created_at");
    await user.click(chips.getByRole("button", { name: "Everything" }));
    await waitFor(() => expect(lastQuery()?.has("status")).toBe(false));
  });

  it("blocks a stale approval until the reviewer chooses, then sends the choice and the revisions seen, with If-Match", async () => {
    const user = userEvent.setup();
    let current = view([staleOp()]);
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([current]),
      "GET /api/v1/proposals/p1": () => ({ body: current }),
      "POST /api/v1/proposals/p1/approve": () => {
        current = view([{ ...staleOp(), stale: false, current_revision: null }], { status: "APPROVED", revision: 2, can_decide: false, modified_by_reviewer: true });
        return { body: { ...current, warnings: [] } };
      },
    });
    renderApp("/review/p1");
    const table = await screen.findByRole("table", { name: "Change 1 fields" });
    const titleRow = within(table).getByRole("row", { name: /^Title Old title/ });
    expect(titleRow).toHaveTextContent("Changed by a person since this was proposed");
    const approve = screen.getByRole("button", { name: "Approve with changes" });
    expect(approve).toBeDisabled();
    expect(screen.getByText("Choose which value to keep for Title.")).toBeInTheDocument();

    await user.click(within(screen.getByRole("group", { name: "Resolve Title" })).getByRole("radio", { name: /Keep the current value/ }));
    expect(approve).toBeEnabled();
    await user.click(approve);
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(1));
    const call = api.callsTo("POST /api/v1/proposals/p1/approve")[0]!;
    expect(call.headers.get("If-Match")).toBe('"1"');
    // No operations and no revision arithmetic: the server applies the filed change (R3-01).
    expect(call.body).toEqual({
      note: null,
      break_glass: false,
      resolutions: [{ seq: 1, skip: false, fields: { title: "current" } }],
      seen_revisions: [{ entity_type: "work", id: "w1", revision: 4 }],
    });
    expect(await screen.findByText("Approved and applied.")).toBeInTheDocument();
  });

  it("on 409 reloads the proposal, says nothing was applied, resets the choices and never retries", async () => {
    const user = userEvent.setup();
    let gets = 0;
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([view([staleOp()])]),
      "GET /api/v1/proposals/p1": () => {
        gets += 1;
        return { body: view([staleOp()]) };
      },
      "POST /api/v1/proposals/p1/approve": apiError(409, "REVISION_CONFLICT", "Changed.", { operation_seq: 1, current_revision: 5 }),
    });
    renderApp("/review/p1");
    await user.click(within(await screen.findByRole("group", { name: "Resolve Title" })).getByRole("radio", { name: /Use the proposed value/ }));
    // Taking the proposed value over the person's is a plain approval of the proposal as filed.
    await user.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByText(/was changed again since this page loaded\. Nothing was applied/)).toBeInTheDocument();
    expect(gets).toBe(2);
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(1);
    expect(within(screen.getByRole("group", { name: "Resolve Title" })).getByRole("radio", { name: /Use the proposed value/ })).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Approve with changes" })).toBeDisabled();
  });

  it("a refetch with a newer value for a chosen field clears the choice (R1-07)", async () => {
    const user = userEvent.setup();
    let current = view([staleOp()]);
    mockApi({ ...reviewer, "GET /api/v1/proposals": listOf([current]), "GET /api/v1/proposals/p1": () => ({ body: current }) });
    const { qc } = renderApp("/review/p1");
    const keep = () => within(screen.getByRole("group", { name: "Resolve Title" })).getByRole("radio", { name: /Keep the current value/ });
    await screen.findByRole("group", { name: "Resolve Title" });
    await user.click(keep());
    expect(screen.getByRole("button", { name: "Approve with changes" })).toBeEnabled();

    // Same proposal revision, but a person retitled the work again (revision 5, a new value).
    const newer = staleOp();
    newer.current_revision = 5;
    newer.base_revisions = [{ entity_type: "work", id: "w1", revision: 3, current_revision: 5 }];
    newer.diff = [{ ...newer.diff[0]!, current: "Second person title" }, newer.diff[1]!];
    current = view([newer]);
    await act(() => qc.invalidateQueries({ queryKey: ["proposals", "one", "p1"] }));
    expect((await screen.findAllByText("Second person title")).length).toBeGreaterThan(0);
    expect(keep()).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Approve with changes" })).toBeDisabled();

    // An identical refetch keeps the choice.
    await user.click(keep());
    await act(() => qc.invalidateQueries({ queryKey: ["proposals", "one", "p1"] }));
    expect(keep()).toBeChecked();
  });

  it("approves a fresh proposal with edited values", async () => {
    const user = userEvent.setup();
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([view([op()])]),
      "GET /api/v1/proposals/p1": { body: view([op()]) },
      "POST /api/v1/proposals/p1/approve": { body: { ...view([op()], { status: "APPROVED", revision: 2, can_decide: false }), warnings: [] } },
    });
    renderApp("/review/p1");
    await user.click(await screen.findByRole("button", { name: "Change the proposed values" }));
    const title = screen.getByLabelText("Proposed title");
    await user.clear(title);
    await user.type(title, "Reviewer title");
    await user.type(screen.getByLabelText("Note (optional)"), "Checked the spine.");
    await user.click(screen.getByRole("button", { name: "Approve with changes" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")[0]!.body).toMatchObject({
      note: "Checked the spine.",
      resolutions: [{ seq: 1, skip: false, fields: { title: { edited: "Reviewer title" } } }],
      seen_revisions: [], // unmoved bases are not named (R4-01)
    });
  });

  it("shows the edition a stale copy goes on and needs an explicit acknowledgement before approving (R1-04)", async () => {
    const user = userEvent.setup();
    const base = { entity_type: "release", id: "r1", revision: 2, current_revision: 3 };
    const create = op({
      command: "AddHolding",
      target_entity_type: null,
      target_id: null,
      expected_revision: null,
      current_revision: null,
      stale: true,
      payload: { release_id: "r1", ownership_kind: "PHYSICAL" },
      diff: [
        { field: "release_id", original: null, current: null, proposed: "r1" },
        { field: "ownership_kind", original: null, current: null, proposed: "PHYSICAL" },
      ],
      base_revisions: [base],
    });
    const stale = view([create], { moved_bases: [{ ...base, operation_seqs: [1], needs_acknowledgement: true, ui_url: "/releases/r1" }] });
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([stale]),
      "GET /api/v1/proposals/p1": { body: stale },
      "POST /api/v1/proposals/p1/approve": { body: { ...view([create], { status: "APPROVED", revision: 2, can_decide: false }), warnings: [] } },
    });
    renderApp("/review/p1");
    const moved = await screen.findByRole("list", { name: "Records changed since proposed" });
    expect(moved).toHaveTextContent("Changed by a person since this was proposed: the edition rev 2 → 3");
    expect(within(moved).getByRole("link", { name: "the edition" })).toHaveAttribute("href", "/releases/r1");
    expect(screen.getByText(/builds on \(but does not edit\)/)).toBeInTheDocument();
    expect(screen.queryByText(/would overwrite their edit/)).not.toBeInTheDocument();

    const approve = screen.getByRole("button", { name: "Approve" });
    expect(approve).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /I checked what a person changed in the edition/ }));
    expect(approve).toBeEnabled();
    await user.click(approve);
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(1));
    // Approved as filed, naming the revision the reviewer saw (and acknowledged).
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")[0]!.body).toEqual({
      note: null,
      break_glass: false,
      seen_revisions: [{ entity_type: "release", id: "r1", revision: 3 }],
    });
  });

  it("a deleted record the change relies on cannot be acknowledged: Approve stays off and the page says to reject (R2-06)", async () => {
    const user = userEvent.setup();
    const base = { entity_type: "release", id: "r1", revision: 2, current_revision: null };
    const create = op({
      command: "AddHolding",
      target_entity_type: null,
      target_id: null,
      expected_revision: null,
      current_revision: null,
      stale: true,
      payload: { release_id: "r1" },
      diff: [{ field: "release_id", original: null, current: null, proposed: "r1" }],
      base_revisions: [base],
    });
    const stale = view([create], { moved_bases: [{ ...base, operation_seqs: [1], needs_acknowledgement: true, ui_url: "/releases/r1" }] });
    const api = mockApi({ ...reviewer, "GET /api/v1/proposals": listOf([stale]), "GET /api/v1/proposals/p1": { body: stale } });
    renderApp("/review/p1");
    expect(await screen.findByRole("list", { name: "Records changed since proposed" })).toHaveTextContent("(rev 2, since deleted)");
    expect(screen.getByText(/This relies on the edition, which a person deleted since it was proposed, so it cannot be approved\. Reject it/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /I checked what a person changed/ })).not.toBeInTheDocument();
    const approve = screen.getByRole("button", { name: "Approve" });
    expect(approve).toBeDisabled();
    await user.click(approve);
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
  });

  it("an admin's own proposal with a deleted record says to withdraw it, not reject (R3-03)", async () => {
    const base = { entity_type: "release", id: "r1", revision: 2, current_revision: null };
    const create = op({
      command: "AddHolding",
      target_entity_type: null,
      target_id: null,
      expected_revision: null,
      current_revision: null,
      stale: true,
      payload: { release_id: "r1" },
      diff: [{ field: "release_id", original: null, current: null, proposed: "r1" }],
      base_revisions: [base],
    });
    const own = view([create], {
      submitter: { kind: "user", id: "u1", label: "user:ada" },
      sponsor: null,
      can_withdraw: true,
      moved_bases: [{ ...base, operation_seqs: [1], needs_acknowledgement: true, ui_url: "/releases/r1" }],
    });
    mockApi({ ...reviewer, "GET /api/v1/proposals": listOf([own]), "GET /api/v1/proposals/p1": { body: own } });
    renderApp("/review/p1");
    expect(await screen.findByText(/so it cannot be approved\. Withdraw it instead; you can propose again/)).toBeInTheDocument();
    expect(screen.queryByText(/Reject it instead/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Withdraw" })).toBeEnabled();
  });

  it("shows a change a person already made as already done, approves it as filed, and shows the skip afterwards (R3-02)", async () => {
    const user = userEvent.setup();
    const base = [{ entity_type: "release", id: "r1", revision: 3, current_revision: 4 }];
    const ident = { scheme: "CUSTOM", value: "SHELF-42" };
    const attach = op({
      command: "AttachIdentifier",
      target_entity_type: "release",
      target_id: "r1",
      current_revision: 4,
      stale: true,
      payload: ident,
      diff: [{ field: "identifiers", original: null, current: ident, proposed: ident }],
      base_revisions: base,
      already_applied: true,
    });
    const notes = op({
      seq: 2,
      command: "UpdateRelease",
      target_entity_type: "release",
      target_id: "r1",
      expected_revision: 4,
      current_revision: 4,
      stale: true,
      payload: { notes: "Signed" },
      diff: [{ field: "notes", original: null, current: null, proposed: "Signed" }],
      base_revisions: base,
    });
    let current = view([attach, notes]);
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([current]),
      "GET /api/v1/proposals/p1": () => ({ body: current }),
      "POST /api/v1/proposals/p1/approve": () => {
        const decided = (o: ProposalOperation, result: Record<string, unknown>) => ({ ...o, stale: false, already_applied: false, result });
        current = view([decided(attach, { seq: 1, reason: "ALREADY_ATTACHED" }), decided(notes, { seq: 2, status: 200, resource_type: "release", resource_id: "r1" })], {
          status: "APPROVED",
          revision: 2,
          can_decide: false,
        });
        return { body: { ...current, warnings: [] } };
      },
    });
    renderApp("/review/p1");
    const first = await screen.findByRole("region", { name: "Change 1" });
    expect(first).toHaveTextContent("Already done");
    expect(first).toHaveTextContent("Already in the record: it already has this value, so approving skips this change.");
    expect(screen.getByRole("region", { name: "Change 2" })).not.toHaveTextContent("Already done");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")[0]!.body).toEqual({
      note: null,
      break_glass: false,
      seen_revisions: [{ entity_type: "release", id: "r1", revision: 4 }],
    });
    expect(await screen.findByText("Not applied: the identifier was already there.")).toBeInTheDocument();
  });

  it("a submitter who cannot decide sees a conflict read-only, with no choice to make (R2-06)", async () => {
    const submitter = { ...loggedIn, "GET /api/v1/auth/me": { body: { ...meBody, effective_scopes: ["catalog:read", "proposals:write"] } } };
    const own = view([staleOp()], { submitter: { kind: "user", id: "u1", label: "user:ada" }, sponsor: null, can_decide: false, can_withdraw: true });
    mockApi({ ...submitter, "GET /api/v1/proposals/p1": { body: own } });
    renderApp("/review/p1");
    const fields = await screen.findByRole("table", { name: "Change 1 fields" });
    const title = within(fields).getByRole("row", { name: /^Title/ });
    expect(title).toHaveTextContent("Person title");
    expect(title).toHaveTextContent("Changed by a person since this was proposed");
    expect(screen.queryByRole("group", { name: "Resolve Title" })).not.toBeInTheDocument();
    expect(screen.queryAllByRole("radio")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Withdraw" })).toBeInTheDocument();
  });

  it("rejects with a required reason, carrying If-Match", async () => {
    const user = userEvent.setup();
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([view([op()])]),
      "GET /api/v1/proposals/p1": { body: view([op()]) },
      "POST /api/v1/proposals/p1/reject": { body: { ...view([op()], { status: "REJECTED", revision: 2, can_decide: false }), warnings: [] } },
    });
    renderApp("/review/p1");
    await user.click(await screen.findByRole("button", { name: "Reject" }));
    const dialog = screen.getByRole("dialog", { name: "Reject this proposal?" });
    await user.click(within(dialog).getByRole("button", { name: "Reject proposal" }));
    expect(within(dialog).getByText("Say why, so the agent and its sponsor know.")).toBeInTheDocument();
    await user.type(within(dialog).getByLabelText("Reason"), "It is the DVD.");
    await user.click(within(dialog).getByRole("button", { name: "Reject proposal" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/reject")).toHaveLength(1));
    const call = api.callsTo("POST /api/v1/proposals/p1/reject")[0]!;
    expect(call.body).toEqual({ note: "It is the DVD." });
    expect(call.headers.get("If-Match")).toBe('"1"');
  });

  it("an admin's own proposal needs break-glass and a note, and offers withdraw instead of reject", async () => {
    const user = userEvent.setup();
    const own = view([op()], { submitter: { kind: "user", id: "u1", label: "user:ada" }, sponsor: null, can_withdraw: true });
    const api = mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([own]),
      "GET /api/v1/proposals/p1": { body: own },
      "POST /api/v1/proposals/p1/approve": { body: { ...own, status: "APPROVED", revision: 2, can_decide: false, can_withdraw: false, warnings: [] } },
    });
    renderApp("/review/p1");
    const approve = await screen.findByRole("button", { name: "Approve" });
    expect(approve).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Withdraw" })).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /break-glass/ }));
    await user.click(approve);
    expect(await screen.findByText("Say why you are approving your own proposal.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(0);
    await user.type(screen.getByLabelText("Note (required)"), "Nobody else is home.");
    await user.click(approve);
    await waitFor(() => expect(api.callsTo("POST /api/v1/proposals/p1/approve")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/proposals/p1/approve")[0]!.body).toEqual({
      note: "Nobody else is home.",
      break_glass: true,
      seen_revisions: [], // unmoved bases are not named (R4-01)
    });
  });

  it("renders evidence as text and photos from their variants", async () => {
    const v = view([op()], {
      rationale: "<script>x</script> spine",
      evidence: {
        identifiers: [{ scheme: "UPC_A", value: "099999000085", symbology: null }],
        image_ids: ["img1"],
        provider_refs: [{ provider: "tmdb", ref: "603", url: "https://evil.example/x" }],
        notes: "Seen on the shelf",
      },
    });
    mockApi({
      ...reviewer,
      "GET /api/v1/proposals": listOf([v]),
      "GET /api/v1/proposals/p1": { body: v },
      "GET /api/v1/images/img1": { body: { id: "img1", variants: [{ size: 320, url: "/api/v1/images/img1/variant/320" }, { size: 1200, url: "/api/v1/images/img1/variant/1200" }] } },
    });
    renderApp("/review/p1");
    expect(await screen.findByText("<script>x</script> spine")).toBeInTheDocument();
    const evidence = screen.getByRole("region", { name: "Evidence" });
    expect(evidence).toHaveTextContent("UPC_A 099999000085");
    expect(evidence).toHaveTextContent("tmdb: 603 (https://evil.example/x)");
    expect(within(evidence).queryByRole("link", { name: /evil/ })).not.toBeInTheDocument();
    expect(await within(evidence).findByRole("img", { name: "Evidence photo 1" })).toHaveAttribute("src", "/api/v1/images/img1/variant/320");
  });
});
