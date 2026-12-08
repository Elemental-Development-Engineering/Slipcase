import { useDecisionDialog } from "@/components/use-decision-dialog";
import { queryKeys } from "@/lib/api/query-keys";
import { useId, useMemo, useReducer, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { proposalsApi, type ProposalOperation, type ProposalView } from "@/lib/api/proposals";
import { useAuth } from "@/features/auth/auth";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/field";
import { cn, tapLink } from "@/lib/utils";
import {
  CONFIDENCE_LABELS,
  ORIGIN_LABELS,
  actorName,
  alreadyApplied,
  age,
  commandLabel,
  decide,
  deletedBases,
  draftKey,
  editText,
  editorKind,
  emptyDraft,
  entityLabel,
  fieldKey,
  fieldLabel,
  fieldStates,
  isTargeted,
  reasonLabel,
  seenRevisions,
  skipLabel,
  targetMoved,
  targetPath,
  unacknowledged,
  type Choice,
  type Decision,
  type Draft,
  type FieldState,
} from "./model";
import { Evidence, StaleBadge, StatusBadge, Value, backLink } from "./parts";

/*
 * `/review/:id` (M6-06; api-contract 13.3, 13.5). Shows what an agent wants to change against what
 * the record says now, and decides it. Every decision carries If-Match on the proposal's revision.
 * A 409 is never retried: the page reloads the proposal, says what moved and makes the reviewer
 * choose again, so a person's edit is never overwritten without someone deciding to.
 */

const when = (iso: string) => new Date(iso).toLocaleString();
const cell = "align-top max-sm:block max-sm:py-1 sm:border-t sm:p-2 max-sm:before:block max-sm:before:text-xs max-sm:before:font-medium max-sm:before:text-muted-foreground max-sm:before:content-[attr(data-label)]";

interface Failure {
  message: string;
  noteError?: string;
}

function toFailure(e: unknown): Failure {
  if (!(e instanceof ApiError)) return { message: NETWORK_ERROR_MESSAGE };
  const codes = e.fieldIssues.map((i) => i.code);
  if (codes.includes("break_glass_requires_note")) return { message: "Approving your own proposal needs a note saying why.", noteError: "Say why you are approving your own proposal." };
  if (codes.includes("break_glass_not_allowed")) return { message: "Only an administrator can approve their own proposal." };
  if (e.code === "SELF_APPROVAL_FORBIDDEN") return { message: "You submitted this proposal, so someone else has to decide it. You can withdraw it instead." };
  if (e.code === "PROPOSAL_SUBMITTER_INACTIVE") return { message: "The agent or person who submitted this is no longer active, so it cannot be approved. Reject it, or make the change yourself." };
  const seq = e.details["operation_seq"];
  const prefix = typeof seq === "number" ? `Change ${seq}: ` : "";
  const fields = e.fieldIssues.map((i) => `${i.field ? `${i.field}: ` : ""}${i.message}`);
  const text = fields.length ? fields.join(" ") : e.message;
  return { message: `${prefix}${text}${e.hint ? ` ${e.hint}` : ""}` };
}

/** What a 409 means here, in words. */
function conflictText(e: ApiError): string {
  if (e.code === "PROPOSAL_NOT_PENDING") return "This proposal was decided or withdrawn while you were looking at it. Nothing you chose was applied.";
  const seq = e.details["operation_seq"];
  if (typeof seq === "number") {
    return `The record that change ${seq} edits was changed again since this page loaded. Nothing was applied. The page now shows the latest values: check the highlighted fields and choose again.`;
  }
  return "Someone else acted on this proposal since this page loaded. Nothing was applied. Check the latest state below.";
}

/* ------------------------------------------------------------------ diff */

function ChoiceFields({ f, choice, onChoose }: { f: FieldState; choice: Choice | undefined; onChoose: (c: Choice) => void }) {
  const name = useId();
  const label = fieldLabel(f.field);
  const option = (value: Choice, text: string, shown: unknown) => (
    <label className="flex min-h-11 items-start gap-3 rounded-xl border bg-card p-2">
      <input type="radio" name={name} className="mt-0.5 size-5 shrink-0 max-sm:size-11" checked={choice === value} onChange={() => onChoose(value)} />
      <span className="flex min-w-0 flex-col">
        <span className="font-medium">{text}</span>
        <Value value={shown} className="text-muted-foreground" />
      </span>
    </label>
  );
  return (
    <fieldset className="flex flex-col gap-2" aria-label={`Resolve ${label}`}>
      <legend className="mb-1 text-sm font-medium">
        {label}: a person changed this after it was proposed. Which value should it have?
      </legend>
      {option("current", "Keep the current value (the person's edit)", f.current)}
      {option("proposed", "Use the proposed value", f.proposed)}
    </fieldset>
  );
}

/** `canDecide`: the conflict choices are a decision, so someone who cannot decide (a submitter
 * who is not a reviewer) sees the diff read-only (R2-06). */
function DiffTable({ op, pending, canDecide, draft, onChoose }: { op: ProposalOperation; pending: boolean; canDecide: boolean; draft: Draft; onChoose: (key: string, c: Choice) => void }) {
  const fields = fieldStates(op, pending);
  const targeted = isTargeted(op);
  const showCurrent = targeted && pending;
  if (fields.length === 0) return <p className="text-sm text-muted-foreground">No field-level changes to show.</p>;
  return (
    <table className="w-full border-collapse text-left text-sm sm:table-fixed" aria-label={`Change ${op.seq} fields`}>
      <thead className="max-sm:sr-only">
        <tr>
          <th scope="col" className="p-2 font-medium sm:w-36">
            Field
          </th>
          {targeted && (
            <th scope="col" className="p-2 font-medium">
              Original
            </th>
          )}
          {showCurrent && (
            <th scope="col" className="p-2 font-medium">
              Current
            </th>
          )}
          <th scope="col" className="p-2 font-medium">
            Proposed
          </th>
        </tr>
      </thead>
      <tbody>
        {fields.flatMap((f) => {
          const rows = [
            <tr key={f.key} className={cn("max-sm:mb-2 max-sm:block max-sm:rounded-xl max-sm:border max-sm:px-3 max-sm:py-2", f.changedByPerson && "bg-warn-bg")} data-changed={f.changedByPerson || undefined}>
              <th scope="row" className={cn(cell, "font-medium")}>
                {fieldLabel(f.field)}
              </th>
              {targeted && (
                <td className={cell} data-label="Original (when proposed)">
                  <Value value={f.original} />
                </td>
              )}
              {showCurrent && (
                <td className={cell} data-label="Current">
                  <Value value={f.current} />
                  {f.changedByPerson && <p className="mt-1 text-xs font-medium">Changed by a person since this was proposed</p>}
                </td>
              )}
              <td className={cell} data-label="Proposed">
                <Value value={f.proposed} />
              </td>
            </tr>,
          ];
          if (pending && canDecide && f.conflict) {
            rows.push(
              <tr key={`${f.key}:choice`} className="max-sm:block">
                <td colSpan={showCurrent ? 4 : 3} className="p-2 max-sm:block max-sm:px-0">
                  <ChoiceFields f={f} choice={draft.choices[f.key]} onChoose={(c) => onChoose(f.key, c)} />
                </td>
              </tr>,
            );
          }
          return rows;
        })}
      </tbody>
    </table>
  );
}

/** Editors for the reviewer's own values of one operation (`{"edited": v}` resolutions). */
function ValueEditors({ op, draft, onEdit }: { op: ProposalOperation; draft: Draft; onEdit: (key: string, text: string) => void }) {
  const keys = Object.keys(op.payload);
  if (keys.length === 0) return <p className="text-sm text-muted-foreground">This change has no values to edit.</p>;
  return (
    <div className="flex flex-col gap-3" role="group" aria-label={`Edit change ${op.seq}`}>
      {keys.map((key) => {
        const k = fieldKey(op.seq, key);
        const sample = op.payload[key];
        const kept = draft.choices[k] === "current";
        const value = draft.edits[k] ?? editText(sample);
        const label = `Proposed ${fieldLabel(key).toLowerCase()}`;
        const kind = editorKind(sample);
        return (
          <Field key={k} label={label} hint={kept ? "You chose to keep the current value, so this is not sent." : kind === "json" ? "JSON, as the agent sent it." : undefined}>
            {(p) =>
              kind === "boolean" ? (
                <Select {...p} disabled={kept} value={value} onChange={(e) => onEdit(k, e.target.value)}>
                  <option value="true">Yes</option>
                  <option value="false">No</option>
                </Select>
              ) : kind === "json" ? (
                <Textarea {...p} disabled={kept} spellCheck={false} className="font-mono" value={value} onChange={(e) => onEdit(k, e.target.value)} />
              ) : (
                <Input {...p} disabled={kept} inputMode={kind === "number" ? "numeric" : undefined} value={value} onChange={(e) => onEdit(k, e.target.value)} />
              )
            }
          </Field>
        );
      })}
    </div>
  );
}

function OperationCard({
  op,
  view,
  draft,
  editing,
  onChoose,
  onEdit,
}: {
  op: ProposalOperation;
  view: ProposalView;
  draft: Draft;
  editing: boolean;
  onChoose: (key: string, c: Choice) => void;
  onEdit: (key: string, text: string) => void;
}) {
  const pending = view.status === "PENDING";
  const path = targetPath(op.target_entity_type, op.target_id);
  const result = op.result as { resource_type?: string; resource_id?: string; reason?: string } | null;
  const resultPath = result ? targetPath(result.resource_type, result.resource_id) : null;
  const done = alreadyApplied(view, op);
  return (
    <section className="flex min-w-0 flex-col gap-3 rounded-2xl border bg-card p-3 sm:p-4" aria-label={`Change ${op.seq}`}>
      <h3 className="flex flex-wrap items-center gap-2 font-medium">
        {view.operations.length > 1 ? `${op.seq}. ` : ""}
        {commandLabel(op.command)}
        {pending && op.stale && <StaleBadge />}
        {done && <span className="rounded-full border px-2 py-0.5 text-xs font-medium">Already done</span>}
      </h3>
      <p className="flex flex-wrap items-center gap-x-3 text-sm text-muted-foreground">
        {path && (
          <Link className={tapLink} to={path}>
            Open the {op.target_entity_type === "work" ? "title" : op.target_entity_type === "release" ? "edition" : "copy"}
          </Link>
        )}
        {op.expected_revision != null && (
          <span>
            Proposed against revision {op.expected_revision}
            {pending && op.current_revision != null && op.current_revision !== op.expected_revision ? `; it is now at ${op.current_revision}` : ""}
          </span>
        )}
        {resultPath && (
          <Link className={tapLink} to={resultPath}>
            Open the result
          </Link>
        )}
      </p>
      {result?.reason && <p className="text-sm">{skipLabel(result.reason)}</p>}
      {done && <p className="text-sm">Already in the record: it already has this value, so approving skips this change.</p>}
      {pending && !done && targetMoved(op) && !fieldStates(op, true).some((f) => f.changedByPerson) && (
        <p className="text-sm">The record changed since this was proposed, but not in the fields below. Approving applies these fields to the current record and leaves the rest alone.</p>
      )}
      {pending && op.stale && !targetMoved(op) && (
        <p className="text-sm">A record this change builds on was changed by a person since it was proposed (listed above). Confirm it still applies before approving.</p>
      )}
      <DiffTable op={op} pending={pending} canDecide={view.can_decide} draft={draft} onChoose={onChoose} />
      {pending && editing && <ValueEditors op={op} draft={draft} onEdit={onEdit} />}
    </section>
  );
}

/** Every record that moved since filing, with a link to it (contract 13.3 `moved_bases`). */
function MovedBases({ view }: { view: ProposalView }) {
  if (view.status !== "PENDING" || view.moved_bases.length === 0) return null;
  const many = view.operations.length > 1;
  return (
    <ul className="list-disc pl-5 text-sm" aria-label="Records changed since proposed">
      {view.moved_bases.map((b) => {
        const path = targetPath(b.entity_type, b.id);
        const label = entityLabel(b.entity_type);
        return (
          <li key={`${b.entity_type}:${b.id}`} className="[overflow-wrap:anywhere]">
            Changed by a person since this was proposed: {path ? <Link className={tapLink} to={path}>{`the ${label}`}</Link> : `the ${label}`}{" "}
            {b.current_revision == null ? `(rev ${b.revision}, since deleted)` : `rev ${b.revision} → ${b.current_revision}`}
            {many ? ` (change ${b.operation_seqs.join(", ")})` : ""}
          </li>
        );
      })}
    </ul>
  );
}

/* ------------------------------------------------------------------ decide */

function decisionHelp(d: Decision, view: ProposalView): string | null {
  if (d.kind === "empty") return "Nothing is left to apply: you kept the person's value everywhere. Reject the proposal instead.";
  if (d.kind !== "approve") return null;
  if (view.operations.every((op) => alreadyApplied(view, op))) return "A person already made every change here. Approving records that and changes nothing.";
  if (d.modified) return "This approves your version: only the fields shown are written, against the record as it is now.";
  return null;
}

type ReviewDraft = {
  draft: Draft;
  values: { kind: "proposed" } | { kind: "editing" };
  breakGlass: { kind: "off" } | { kind: "on" };
  acknowledgement: { kind: "unconfirmed" } | { kind: "confirmed" };
};

type ReviewDraftAction =
  | { type: "choose"; key: string; choice: Choice }
  | { type: "edit"; key: string; value: string }
  | { type: "toggle_editor" }
  | { type: "toggle_break_glass" }
  | { type: "toggle_acknowledgement" };

function reviewDraftReducer(state: ReviewDraft, action: ReviewDraftAction): ReviewDraft {
  switch (action.type) {
    case "choose":
      return { ...state, draft: { ...state.draft, choices: { ...state.draft.choices, [action.key]: action.choice } } };
    case "edit":
      if (state.values.kind !== "editing") return state;
      return { ...state, draft: { ...state.draft, edits: { ...state.draft.edits, [action.key]: action.value } } };
    case "toggle_editor":
      return state.values.kind === "editing"
        ? { ...state, values: { kind: "proposed" }, draft: { ...state.draft, edits: {} } }
        : { ...state, values: { kind: "editing" } };
    case "toggle_break_glass":
      return { ...state, breakGlass: { kind: state.breakGlass.kind === "on" ? "off" : "on" } };
    case "toggle_acknowledgement":
      return { ...state, acknowledgement: { kind: state.acknowledgement.kind === "confirmed" ? "unconfirmed" : "confirmed" } };
  }
}

function DecisionPanel({ view, onConflict }: { view: ProposalView; onConflict: (message: string) => Promise<void> }) {
  const { me, isAdmin } = useAuth();
  const qc = useQueryClient();
  const keys = useRef(new SubmissionKey());
  const [review, updateReview] = useReducer(reviewDraftReducer, undefined, (): ReviewDraft => ({
    draft: emptyDraft(),
    values: { kind: "proposed" },
    breakGlass: { kind: "off" },
    acknowledgement: { kind: "unconfirmed" },
  }));
  const { draft } = review;
  const editing = review.values.kind === "editing";
  const breakGlass = review.breakGlass.kind === "on";
  const acknowledged = review.acknowledgement.kind === "confirmed";
  const [note, setNote] = useState("");
  type Approval = { status: "idle" | "submitting" } | { status: "error"; failure: Failure };
  const [approval, setApproval] = useReducer((_: Approval, next: Approval) => next, { status: "idle" });
  const { state: modal, dispatch } = useDecisionDialog<"reject" | "withdraw", Failure>();
  const dialog = modal.kind;
  const failure = approval.status === "error" ? approval.failure : null;
  const dialogFailure = modal.kind !== "closed" && modal.request.status === "error" ? modal.request.failure : null;
  const busy = approval.status === "submitting" || (modal.kind !== "closed" && modal.request.status === "submitting");
  const breakGlassId = useId();
  const ackId = useId();

  const own = me?.actor.kind === view.submitter.kind && me?.actor.id === view.submitter.id;
  const needsBreakGlass = own && isAdmin && view.can_decide;
  const actionable = view.status === "PENDING" && (view.can_decide || view.can_withdraw);
  const decision = useMemo(() => decide(view, draft), [view, draft]);
  const help = decisionHelp(decision, view);
  const needsAck = unacknowledged(view).length > 0;
  // A record it relies on is gone: nothing the reviewer acknowledges can make approval succeed.
  const gone = deletedBases(view);

  async function act(fn: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    if (dialog === "closed") setApproval({ status: "submitting" });
    else dispatch({ type: "submit" });
    try {
      await fn();
      keys.current.reset();
      await qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== queryKeys.me[0] });
      if (dialog === "closed") setApproval({ status: "idle" });
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        // Never retried: reload what is there now and make the reviewer choose again.
        keys.current.reset();
        if (dialog === "closed") setApproval({ status: "idle" });
        else dispatch({ type: "success" });
        await onConflict(conflictText(e));
      } else {
        if (dialog === "closed") setApproval({ status: "error", failure: toFailure(e) });
        else dispatch({ type: "error", failure: toFailure(e) });
      }
      return false;

    }
  }

  async function approve() {
    if (decision.kind === "blocked" || decision.kind === "empty" || gone.length > 0 || (needsAck && !acknowledged)) return;
    const trimmed = note.trim() || null;
    const body = {
      note: trimmed,
      break_glass: needsBreakGlass && breakGlass,
      ...(decision.resolutions.length > 0 ? { resolutions: decision.resolutions } : {}),
      // The revisions the reviewer saw (and acknowledged, where it asks); the server applies the
      // changes against them and 409s if any has moved again (contract 13.5).
      seen_revisions: seenRevisions(view),
    };
    if (body.break_glass && !trimmed) {
      setApproval({ status: "error", failure: { message: "Approving your own proposal needs a note saying why.", noteError: "Say why you are approving your own proposal." } });
      return;
    }
    await act(() => proposalsApi.approve(view.id, view.revision, body, keys.current.for({ a: "approve", id: view.id, rev: view.revision, body })));
  }

  async function rejectOrWithdraw(kind: "reject" | "withdraw") {
    if (modal.kind !== kind) return;
    const text = modal.reason.trim() || null;
    if (kind === "reject" && !text) {
      dispatch({ type: "error", failure: { message: "Say why, so the agent and its sponsor know.", noteError: "Say why, so the agent and its sponsor know." } });
      return;
    }
    const ok = await act(() =>
      kind === "reject"
        ? proposalsApi.reject(view.id, view.revision, text, keys.current.for({ a: kind, id: view.id, rev: view.revision, text }))
        : proposalsApi.withdraw(view.id, view.revision, text, keys.current.for({ a: kind, id: view.id, rev: view.revision, text })),
    );
    if (ok) dispatch({ type: "success" });
  }

  const closeDialog = () => dispatch({ type: "close" });

  return (
    <>
      <section className="flex flex-col gap-3" aria-label="Changes">
        <h2 className="text-lg font-medium">{view.operations.length === 1 ? "The change" : `The changes (${view.operations.length})`}</h2>
        {view.operations.map((op) => (
          <OperationCard
            key={op.seq}
            op={op}
            view={view}
            draft={draft}
            editing={editing}
            onChoose={(key, choice) => updateReview({ type: "choose", key, choice })}
            onEdit={(key, value) => updateReview({ type: "edit", key, value })}
          />
        ))}
      </section>

      {actionable && view.can_decide && (
        <section className="flex flex-col gap-3" aria-label="Decision">
          <h2 className="text-lg font-medium">Decide</h2>
          {failure && <Alert variant="danger">{failure.message}</Alert>}
          <div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-pressed={editing}
              onClick={() => updateReview({ type: "toggle_editor" })}
            >
              {editing ? "Discard my value changes" : "Change the proposed values"}
            </Button>
          </div>
          <Field label={needsBreakGlass && breakGlass ? "Note (required)" : "Note (optional)"} error={failure?.noteError}>
            {(p) => <Textarea {...p} value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />}
          </Field>
          {needsBreakGlass && (
            <label htmlFor={breakGlassId} className="flex min-h-11 items-start gap-3 text-sm">
              <input id={breakGlassId} type="checkbox" className="mt-0.5 size-5 shrink-0 max-sm:size-11" checked={breakGlass} onChange={() => updateReview({ type: "toggle_break_glass" })} />
              <span>
                You submitted this yourself. Approve it anyway (break-glass). This is recorded with your note, and normally someone else should decide it.
              </span>
            </label>
          )}
          {gone.length > 0 ? (
            <Alert variant="warning">
              This relies on {gone.map((b) => `the ${entityLabel(b.entity_type)}`).join(" and ")}, which a person deleted since it was proposed, so it cannot be approved.{" "}
              {own ? "Withdraw it instead; you can propose again" : "Reject it instead; the agent can propose again"} against what is there now.
            </Alert>
          ) : needsAck && (
            <label htmlFor={ackId} className="flex min-h-11 items-start gap-3 text-sm">
              <input id={ackId} type="checkbox" className="mt-0.5 size-5 shrink-0 max-sm:size-11" checked={acknowledged} onChange={() => updateReview({ type: "toggle_acknowledgement" })} />
              <span>
                I checked what a person changed in {unacknowledged(view).map((b) => `the ${entityLabel(b.entity_type)}`).join(", ")} since this was proposed, and this change
                still applies.
              </span>
            </label>
          )}
          {decision.kind === "blocked" && (
            <Alert variant="warning">
              <ul className="list-disc pl-5">
                {decision.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            </Alert>
          )}
          {help && <p className="max-w-prose text-sm text-muted-foreground">{help}</p>}
          {needsBreakGlass && !breakGlass && <p className="text-sm text-muted-foreground">To approve your own proposal, tick break-glass and add a note. Or withdraw it.</p>}
        </section>
      )}

      {actionable && (
        <div role="group" aria-label="Proposal decisions" className="sticky bottom-[calc(4.5rem+env(safe-area-inset-bottom))] z-10 -mx-4 flex flex-wrap gap-2 border-t px-4 py-3 sc-glass sm:mx-0 sm:rounded-xl sm:border md:bottom-0">
          {view.can_decide && (
            <Button
              type="button"
              disabled={busy || decision.kind === "blocked" || decision.kind === "empty" || gone.length > 0 || (needsBreakGlass && !breakGlass) || (needsAck && !acknowledged)}
              onClick={() => void approve()}
            >
              {/* Until it is resolved, a conflict or an unreadable edit reads as an approval with changes. */}
              {busy ? "Working…" : (decision.kind === "approve" && decision.modified) || decision.kind === "blocked" ? "Approve with changes" : "Approve"}
            </Button>
          )}
          {view.can_decide && !own && (
            <Button type="button" variant="outline" disabled={busy} onClick={() => dispatch({ type: "open", kind: "reject" })}>
              Reject
            </Button>
          )}
          {view.can_withdraw && (
            <Button type="button" variant="outline" disabled={busy} onClick={() => dispatch({ type: "open", kind: "withdraw" })}>
              Withdraw
            </Button>
          )}
        </div>
      )}

      <Dialog open={dialog !== "closed"} onClose={closeDialog} title={dialog === "reject" ? "Reject this proposal?" : "Withdraw this proposal?"}>
        <p className="text-sm">{dialog === "reject" ? "Nothing changes in the catalog. The submitter sees your reason." : "Nothing changes in the catalog, and it leaves the review queue."}</p>
        {dialogFailure && !dialogFailure.noteError && <Alert variant="danger">{dialogFailure.message}</Alert>}
        <Field label={dialog === "reject" ? "Reason" : "Reason (optional)"} error={dialogFailure?.noteError}>
          {(p) => <Textarea {...p} value={modal.kind === "closed" ? "" : modal.reason} disabled={busy} onChange={(e) => dispatch({ type: "edit", reason: e.target.value })} maxLength={2000} />}
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant={dialog === "reject" ? "danger" : "default"} disabled={busy} onClick={() => dialog !== "closed" && void rejectOrWithdraw(dialog)}>
            {dialog === "reject" ? "Reject proposal" : "Withdraw proposal"}
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={closeDialog}>
            Cancel
          </Button>
        </div>
      </Dialog>
    </>
  );
}

/* ------------------------------------------------------------------ page */

function Summary({ view }: { view: ProposalView }) {
  return (
    <dl className="grid max-w-2xl grid-cols-1 gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
      <dt className="text-muted-foreground">Submitted by</dt>
      <dd className="[overflow-wrap:anywhere]">{actorName(view.submitter)}</dd>
      {view.sponsor && (
        <>
          <dt className="text-muted-foreground">Sponsor</dt>
          <dd className="[overflow-wrap:anywhere]">{actorName(view.sponsor)}</dd>
        </>
      )}
      <dt className="text-muted-foreground">How it arrived</dt>
      <dd>{ORIGIN_LABELS[view.origin] ?? view.origin}</dd>
      <dt className="text-muted-foreground">Why it needs review</dt>
      <dd>{view.review_reasons.length ? view.review_reasons.map(reasonLabel).join("; ") : "Submitted for review"}</dd>
      <dt className="text-muted-foreground">Confidence</dt>
      <dd>{view.confidence_category ? (CONFIDENCE_LABELS[view.confidence_category] ?? view.confidence_category) : "Not stated"}</dd>
      <dt className="text-muted-foreground">Submitted</dt>
      <dd>
        <time dateTime={view.created_at}>{when(view.created_at)}</time> ({age(view.created_at)})
      </dd>
      {view.reviewer && view.reviewed_at && (
        <>
          <dt className="text-muted-foreground">{view.status === "APPROVED" ? "Approved by" : "Rejected by"}</dt>
          <dd>
            {actorName(view.reviewer)}, {when(view.reviewed_at)}
            {view.break_glass ? " (break-glass self-approval)" : ""}
            {view.modified_by_reviewer ? " (with the reviewer's changes)" : ""}
          </dd>
        </>
      )}
      {view.withdrawn_at && (
        <>
          <dt className="text-muted-foreground">Withdrawn</dt>
          <dd>{when(view.withdrawn_at)}</dd>
        </>
      )}
      {view.review_note && (
        <>
          <dt className="text-muted-foreground">Note</dt>
          <dd className="whitespace-pre-wrap [overflow-wrap:anywhere]">{view.review_note}</dd>
        </>
      )}
    </dl>
  );
}

export function ReviewPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.proposals.detail(id), queryFn: () => proposalsApi.get(id), retry: false });
  const [notice, setNotice] = useState<string | null>(null);
  // Bumped after a 409 so the decision panel (choices, edits) starts over on the reloaded proposal.
  const [round, setRound] = useState(0);

  const { canReview } = useAuth();
  // A submitter without proposals:approve can open their own proposal, but not the queue.
  const back = canReview ? (
    <Link to="/review" className={backLink}>
      Review queue
    </Link>
  ) : (
    <Link to="/library" className={backLink}>
      Library
    </Link>
  );
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <div className="flex flex-col gap-4">
        {back}
        <Alert variant="danger">{missing ? "That proposal does not exist, or you cannot see it." : "Could not load this proposal."}</Alert>
      </div>
    );
  }
  const view = q.data;
  const pending = view.status === "PENDING";
  return (
    <div className="flex flex-col gap-6">
      {back}
      <h1 className="flex flex-wrap items-center gap-3 font-serif text-2xl">
        {[...new Set(view.operations.map((o) => commandLabel(o.command)))].join(", ") || "Proposal"}
        <StatusBadge status={view.status} />
      </h1>
      {notice && (
        <Alert variant="warning">
          <p>{notice}</p>
          <button type="button" className="mt-2 min-h-11 min-w-11 underline" onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </Alert>
      )}
      {pending && view.stale && (
        <Alert variant="warning">
          <div className="flex flex-col gap-2">
            {view.operations.some(targetMoved) && (
              <p>
                A person changed a record this proposal edits after it was made. Approving it as filed would overwrite their edit, so the highlighted fields
                need your choice first. Fields the proposal does not touch are never changed.
              </p>
            )}
            {unacknowledged(view).length > 0 && (
              <p>
                A person changed a record this proposal builds on (but does not edit) after it was made. Nothing of theirs is overwritten, but check that the
                change still makes sense, then confirm below.
              </p>
            )}
            <MovedBases view={view} />
          </div>
        </Alert>
      )}
      {view.status === "APPROVED" && <Alert>Approved and applied.</Alert>}
      <Summary view={view} />
      <section className="flex flex-col gap-2" aria-label="Rationale">
        <h2 className="text-lg font-medium">Rationale</h2>
        {view.rationale ? (
          <p className="max-w-prose whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{view.rationale}</p>
        ) : (
          <p className="text-sm text-muted-foreground">No rationale given.</p>
        )}
      </section>
      <section className="flex flex-col gap-2" aria-label="Evidence">
        <h2 className="text-lg font-medium">Evidence</h2>
        <Evidence evidence={view.evidence} />
      </section>
      <DecisionPanel
        key={`${draftKey(view)}:${round}`}
        view={view}
        onConflict={async (message) => {
          await q.refetch();
          setRound((r) => r + 1);
          setNotice(message);
        }}
      />
    </div>
  );
}
