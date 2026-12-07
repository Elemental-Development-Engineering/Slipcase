# ADR-0006: Agent permissions and proposal policy

Status: Accepted, 2026-11-07

## Context

Agents act through scoped tokens on behalf of a sponsoring user (spec §7.4, SC-05, SC-13). Some
agents can be reached through chat gateways, so anyone who can message the agent can request
catalog actions (plan §12.6). Several kinds of change need human review:

- uncertain edition mappings;
- coverage claims;
- changes to user-confirmed fields;
- merges and deletes;
- bulk edits.

Agents must never approve their own changes (plan §7.3). Activity history is personal and must not
leak across profiles.

## Decision

1. **Roles** are `admin`, `editor` and `viewer` (D21). An editor may carry `can_review`, which
   grants `proposals:approve`. A DB CHECK allows `can_review` only on editors.

   | Role | Capabilities |
   |---|---|
   | viewer | `catalog:read`, `activity:read`, `activity:write`, the activity scopes only for own or granted profiles |
   | editor | viewer ∪ `catalog:write`, `images:write`, `proposals:write` |
   | admin | all scopes, including `proposals:approve` and `admin` |

2. **Profile access.** Access to a person's profile comes from `user_person_access` rows
   (`view|edit`). Admin implicitly edits all profiles. Creating a user with a linked person also
   inserts an `edit` row for that person. A scope alone never crosses a profile ACL. The check runs
   in the domain layer, not only in routes.
3. **Effective agent permissions** (D24):
   - Effective scopes = token scopes ∩ sponsor role capabilities.
   - Token profile grants ⊆ sponsor profile access.
   - `default_person_id` must fall within the token's grants.
   - All three are recomputed on every request.
   - Creation rejects a token whose scopes or grants exceed the sponsor's.
   - **MVP restriction:** agent tokens cannot be granted `admin` or `proposals:approve`. Requests
     for either return `422 VALIDATION_FAILED`.
4. **Review hook** (D19). `ReviewPolicy.evaluate(command, actor)` returns `requires_review` and
   reasons.
   - M1 ships the hook, but nothing requires review yet.
   - M6 policy for agents:
     - These require review: uncertain edition/Release mapping, TV coverage claims, edits to
       user-confirmed fields, identifier conflicts, merges, retirements and deletes, and bulk
       operations.
     - Adding a Holding to an already `VERIFIED` Release with `EXACT_IDENTIFIER` evidence may be
       direct when scopes allow.
   - Humans with write capability are not subject to review in MVP, except for destructive
     merges, which are admin-reviewed (plan §7.2).
5. **Review fallback** (D19, SC-14).
   - The policy is evaluated only after the command has passed its domain invariants, with its
     canonical writes staged (ADR-0003 §2). If review is required, the staged writes are rolled
     back before either response below, so a proposal is never filed for an invalid change.
   - By default, a command that requires review returns `403 REVIEW_REQUIRED` with
     `details.proposal`.
   - With `?review_fallback=proposal`, the server files the proposal and returns
     `202 {proposal_id}`. The parameter requires `proposals:write`, checked in the authorise step
     whether or not review turns out to be needed; without it the response is
     `403 INSUFFICIENT_SCOPE` (§6).
   - A dry-run reports `requires_review` and the would-be proposal without filing it. An invalid
     change reports its invariant error instead, never `requires_review`. Response shapes are in
     docs/api-contract.md.
6. **Proposals** (DB-006, M6).
   - A proposal is a typed list of allowed domain commands (`proposal_operations`). Each operation
     carries a target, `expected_revision`, a payload and a human-readable diff, plus the
     proposal's rationale, evidence and confidence category. It is never SQL or code.
   - Statuses: `PENDING` → `APPROVED` (approved *and applied* atomically in one transaction, with
     all invariants revalidated), `REJECTED`, or `WITHDRAWN` (by the submitter).
   - **Authorisation at submission.** `?review_fallback=proposal` and `POST /proposals` both
     require `proposals:write`. Each operation is validated as if the submitter performed it
     directly: effective scopes (token scopes ∩ sponsor for agents), profile grants for activity
     operations, and all domain invariants. Only the review policy itself is skipped. An
     operation the submitter could not perform directly is rejected at submission with the same
     error a direct call would get. For review fallback this is the pipeline's own invariant step,
     which precedes the review policy (§5).
   - **Authorisation at approval.** Everything is **re-validated under the reviewer's
     permissions** inside the approval transaction. The reviewer needs `proposals:approve` plus
     every capability and profile grant that each operation needs; otherwise
     `403 INSUFFICIENT_SCOPE` / `403 PROFILE_FORBIDDEN`, and the proposal stays `PENDING`. All
     invariants are re-checked.
   - **Submitter must still be active.** At approval the submitter must still be active: an agent
     token not revoked or expired and its sponsor not disabled, or a human submitter not
     disabled. Otherwise approval returns `409 PROPOSAL_SUBMITTER_INACTIVE`. The proposal stays
     `PENDING`, and the reviewer may reject it.
   - Stale approval: each operation's `expected_revision` is checked at approval. If any target
     revision has moved, the proposal returns `409 REVISION_CONFLICT` with current state and stays
     `PENDING` for re-review or adjustment. It never overwrites.
   - Reviewer ≠ submitter, otherwise `403 SELF_APPROVAL_FORBIDDEN`. The submitting agent's sponsor
     may approve; this is the normal flow.
   - An admin may approve their own proposal only with an explicit `break_glass: true` and a note,
     which is audited.
7. **Audit.** Every decision is audited with actor and sponsor (D25). The proposal id is recorded
   on the resulting audit rows.

### M6 amendments (2026-11-08)

- **Submission scope** (api-contract §13.1 P4): `proposals:write` stands in for `catalog:write` at
  submission when the agent's sponsor holds `catalog:write`, so a `catalog:read` +
  `proposals:write` agent (the plan §12.6 starting point) can propose catalog changes. Profile
  grants and every other scope are still required, and approval re-validates everything under the
  reviewer, so nothing can be laundered.
- **Staleness** also covers the entities an operation relies on (`base_revisions`, §13.1 P5), not
  only its target.
- The policy matrix, reasons and the closed command set are api-contract §13.1-§13.2.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Token scopes alone (no sponsor bound) | A token could outlive or exceed its human's rights. Violates SC-13. |
| Allow `proposals:approve` on tokens with self-approval checks | Shared-sponsor and chat-gateway scenarios make "self" ambiguous. Can be revisited after MVP. |
| Everything from agents goes to review | The queue becomes a burden. Spec §7.4 allows trusted copy-adds. |
| Generic patch proposals (JSON Patch on rows) | Bypasses domain invariants and cannot be revalidated meaningfully. |
| Silent last-writer-wins on approval | Overwrites newer human edits (plan §7.3). |

## Consequences

- Permission logic is centralised in one actor and permission module with a parametrised role ×
  scope × profile test matrix (plan §15.4).
- Downgrading a sponsor immediately narrows that sponsor's agents. Disabling a sponsor returns
  `401 UNAUTHENTICATED` with `reason: sponsor_disabled` (D24).
- The review UI (M6-06) is required before agents get any review-gated write path.
- The docs/security.md permission matrix is the human-readable form of this ADR.

## Tests/evidence that would cause reconsideration

- Agent acceptance (M6-09) shows the review queue dominated by trivially correct items. That would
  argue for loosening the direct-write policy.
- A real household need for an agent reviewer, such as a dedicated review agent. That would
  revisit `proposals:approve` on tokens with explicit anti-self-approval rules.
- Any negative test in which a scope, grant or sponsor change fails to take effect on the next
  request.
