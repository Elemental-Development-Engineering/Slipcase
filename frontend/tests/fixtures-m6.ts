import type { ProposalOperation, ProposalView } from "@/lib/api/proposals";

/** An UpdateWork operation retitling `w1`, filed at revision 3 (not stale). */
export function op(over: Partial<ProposalOperation> = {}): ProposalOperation {
  return {
    seq: 1,
    command: "UpdateWork",
    target_entity_type: "work",
    target_id: "w1",
    expected_revision: 3,
    current_revision: 3,
    stale: false,
    payload: { title: "Agent title", description: "Agent blurb" },
    diff: [
      { field: "title", original: "Old title", current: "Old title", proposed: "Agent title" },
      { field: "description", original: null, current: null, proposed: "Agent blurb" },
    ],
    base_revisions: [{ entity_type: "work", id: "w1", revision: 3, current_revision: 3 }],
    already_applied: false,
    result: null,
    ...over,
  };
}

export function view(operations: ProposalOperation[], over: Partial<ProposalView> = {}): ProposalView {
  return {
    id: "p1",
    status: "PENDING",
    origin: "DIRECT",
    submitter: { kind: "agent", id: "a1", label: "agent:malcador" },
    sponsor: { kind: "user", id: "u1", label: "user:ada" },
    rationale: "Spine says so.",
    confidence_category: null,
    evidence: { identifiers: [], image_ids: [], provider_refs: [], notes: null },
    review_reasons: ["USER_CONFIRMED_FIELD_CHANGE"],
    operations,
    stale: operations.some((o) => o.stale),
    moved_bases: [],
    reviewer: null,
    reviewed_at: null,
    review_note: null,
    break_glass: false,
    modified_by_reviewer: false,
    applied_result: null,
    withdrawn_at: null,
    source_request_id: null,
    revision: 1,
    created_at: "2026-11-08T10:00:00.000Z",
    updated_at: "2026-11-08T10:00:00.000Z",
    can_decide: true,
    can_withdraw: false,
    ui_url: "https://catalog.example.lan/review/p1",
    ...over,
  };
}
