import { useRef, useState } from "react";
import { Link } from "react-router";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { activityApi, type ActivitySession, type ActivitySessionCreate, type ActivityState, type ActivitySessionPatch, type ActivitySessionResponse } from "@/lib/api/activity";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { issuesToMap } from "@/components/field";
import { tapLink } from "@/lib/utils";
import type { WorkType } from "@/lib/api/client";
import { againLabel, againState, canMove, isTerminal, stateLabel, transitionLabel } from "./model";

/** Every activity list and summary lives under this key prefix. */
export const ACTIVITY_KEY = ["activity"] as const;
export const sessionKey = (id: string) => ["activity-session", id] as const;

/** After any activity write: lists, summaries, the session and the Work page (its `activity`). */
export async function refreshActivity(qc: QueryClient, s: { id?: string; work?: { id: string } } | null): Promise<void> {
  const jobs = [qc.invalidateQueries({ queryKey: ACTIVITY_KEY })];
  if (s?.id) jobs.push(qc.invalidateQueries({ queryKey: sessionKey(s.id) }));
  if (s?.work) jobs.push(qc.invalidateQueries({ queryKey: ["work", s.work.id] }));
  await Promise.all(jobs);
}

/**
 * A terminal log refused because the person has an open session on the Work (A7): the two ways
 * on are finishing that session (PATCH with its revision) or logging a separate past session
 * next to it (`alongside_open: true`).
 */
export interface OpenSessionChoice {
  session: { id: string; revision: number };
  /** False when the open session cannot legally move to the requested state (section 4.5). */
  canEnd: boolean;
  body: ActivitySessionCreate;
}

export interface ActionFailure {
  message: string;
  /** 409 ACTIVE_SESSION_EXISTS: the person's open session, to offer instead. */
  openSessionId?: string;
  /** 409 ACTIVE_SESSION_EXISTS for a terminal create: what the user may do about it. */
  openChoice?: OpenSessionChoice;
  /** The session changed elsewhere (409 REVISION_CONFLICT, 412, 428): the latest was reloaded. */
  stale?: boolean;
  /** 422 field issues by field (`started_on`, `completed_on`, `holding_id`, ...), for forms. */
  fields?: Record<string, string>;
}

export function toActionFailure(e: unknown): ActionFailure {
  if (!(e instanceof ApiError)) return { message: NETWORK_ERROR_MESSAGE };
  if (e.status === 409 && e.code === "ACTIVE_SESSION_EXISTS") {
    const id = typeof e.details["session_id"] === "string" ? e.details["session_id"] : undefined;
    return { message: `${e.message} Finish or end that one first; a reread starts once it has ended.`, ...(id && { openSessionId: id }) };
  }
  if (e.isConflict || e.isPreconditionRequired || e.status === 412) {
    return { message: "This session changed elsewhere (another device or an agent). The latest version is shown now; check it and try again.", stale: true };
  }
  if (e.status === 403) return { message: e.code === "PROFILE_FORBIDDEN" ? "You can see this person's activity but not change it." : e.message };
  if (e.status === 404) return { message: "That session no longer exists, or it is not shared with you." };
  if (e.code === "VALIDATION_FAILED" && e.fieldIssues.length) return { message: e.fieldIssues.map((i) => i.message).join(" "), fields: issuesToMap(e.fieldIssues) };
  return { message: e.hint ? `${e.message} ${e.hint}` : e.message };
}

/** The created state's verb for the choice buttons: "read" for books, "watch" otherwise. */
const pastNoun = (t: WorkType | undefined) => (t === "BOOK" ? "read" : "watch");

export function FailureAlert({ failure, writes, workType, onResolved }: { failure: ActionFailure | null; writes?: ActivityWrites; workType?: WorkType; onResolved?: (res: ActivitySessionResponse) => void }) {
  if (!failure) return null;
  const choice = writes ? failure.openChoice : undefined;
  const resolve = async (call: () => Promise<ActivitySessionResponse | null>) => {
    const res = await call();
    if (res) onResolved?.(res);
  };
  return (
    <Alert variant={failure.stale ? "warning" : "danger"}>
      <p>{failure.message}</p>
      {choice && writes && (
        <div className="mt-2 flex flex-wrap gap-2">
          {choice.canEnd && (
            <Button size="sm" disabled={writes.busy} onClick={() => void resolve(writes.finishOpen)}>
              {choice.body.state === "COMPLETED" ? "Mark the open session finished" : `End the open session (${stateLabel(choice.body.state, workType ?? "BOOK")})`}
            </Button>
          )}
          <Button size="sm" variant="outline" disabled={writes.busy} onClick={() => void resolve(writes.logAlongside)}>
            Log a separate past {pastNoun(workType)}
          </Button>
        </div>
      )}
      {failure.openSessionId && (
        <Link className={`${tapLink} mt-1 inline-block`} to={`/activity/sessions/${failure.openSessionId}`}>
          Open that session
        </Link>
      )}
    </Alert>
  );
}

export type ActivityWrites = ReturnType<typeof useActivityWrites>;

/**
 * Create and transition sessions with one stable Idempotency-Key per logical action (a double
 * click or a retry of the same action can never log twice), and refresh everything that shows
 * activity afterwards. Conflicts refetch so the user sees the current state.
 */
export function useActivityWrites() {
  const qc = useQueryClient();
  const keys = useRef(new SubmissionKey());
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<ActionFailure | null>(null);

  async function run(payload: unknown, call: (idem: { "Idempotency-Key": string }) => Promise<ActivitySessionResponse>, ctx: { id?: string; work?: { id: string } }, created?: ActivitySessionCreate) {
    setBusy(true);
    setFailure(null);
    try {
      const res = await call(keys.current.for(payload));
      keys.current.reset();
      await refreshActivity(qc, { id: res.id, work: res.work });
      return res;
    } catch (e) {
      const f = toActionFailure(e);
      const revision = e instanceof ApiError ? e.details["revision"] : undefined;
      // A terminal log met an open session (A7): offer the two ways on, and keep the current
      // view until the user picks one (a refresh would replace the form that asked).
      if (created && !created.alongside_open && isTerminal(created.state) && f.openSessionId && typeof revision === "number") {
        const openState = (e as ApiError).details["state"];
        // Without a state from the server, offer the move and let the server decide.
        const canEnd = typeof openState !== "string" || canMove(openState as ActivityState, created.state);
        f.openChoice = { session: { id: f.openSessionId, revision }, canEnd, body: created };
        f.message = canEnd
          ? `${(e as ApiError).message} End that session now, or log this as a separate, earlier one and keep that session open.`
          : `${(e as ApiError).message} That session is only planned, so it cannot be ended this way; you can log this as a separate, earlier one and keep it.`;
        setFailure(f);
        return null;
      }
      setFailure(f);
      if (f.stale || f.openSessionId || (e instanceof ApiError && e.status === 404)) await refreshActivity(qc, ctx);
      return null;
    } finally {
      setBusy(false);
    }
  }

  const create = (body: ActivitySessionCreate) => run({ create: body }, (idem) => activityApi.createSession(body, idem), { work: { id: body.work_id } }, body);
  const patch = (s: Pick<ActivitySession, "id" | "revision"> & { work: { id: string } }, body: ActivitySessionPatch) =>
    run({ patch: s.id, revision: s.revision, body }, (idem) => activityApi.patchSession(s.id, s.revision, body, idem), { id: s.id, work: s.work });

  return {
    busy,
    failure,
    clear: () => setFailure(null),
    create,
    patch,
    /** Finish the open session with the refused log's state, dates and context (If-Match: its revision). */
    finishOpen: async () => {
      const c = failure?.openChoice;
      if (!c) return null;
      const b = c.body;
      const body: ActivitySessionPatch = { state: b.state };
      for (const k of ["started_on", "completed_on", "release_id", "holding_id", "external_reference_url"] as const) if (b[k] != null) body[k] = b[k];
      return patch({ id: c.session.id, revision: c.session.revision, work: { id: b.work_id } }, body);
    },
    /** Log the refused session as a separate (past) one; the open session stays open and current. */
    logAlongside: async () => {
      const c = failure?.openChoice;
      return c ? create({ ...c.body, alongside_open: true }) : null;
    },
  };
}

/**
 * The one-click moves for a session: exactly its `allowed_transitions` (A9; no client-side state
 * table), plus "Read again" / "Watch again" once the current session has ended (A8). A move to a
 * terminal state sends only `state`: the server never adds a date and neither does this (A6).
 */
export function SessionActions({ session, onDone, showDetails = true }: { session: ActivitySession; onDone?: (res: ActivitySessionResponse, what: "patch" | "again") => void; showDetails?: boolean }) {
  const w = useActivityWrites();
  const type = session.work.type;
  const who = session.person.display_name;
  const again = session.can_edit && session.is_current && isTerminal(session.state);
  return (
    <div className="flex flex-col gap-2">
      <FailureAlert failure={w.failure} />
      <div className="flex flex-wrap gap-2">
        {session.can_edit &&
          session.allowed_transitions.map((to) => (
            <Button
              key={to}
              size="sm"
              variant={to === "COMPLETED" ? "default" : "outline"}
              disabled={w.busy}
              aria-label={`${transitionLabel(to, session.state, type)}: ${session.work.title} (${who})`}
              onClick={async () => {
                const res = await w.patch(session, { state: to });
                if (res) onDone?.(res, "patch");
              }}
            >
              {transitionLabel(to, session.state, type)}
            </Button>
          ))}
        {again && (
          <Button
            size="sm"
            variant="outline"
            disabled={w.busy}
            aria-label={`${againLabel(type)}: ${session.work.title} (${who})`}
            onClick={async () => {
              const res = await w.create({ person_id: session.person.id, work_id: session.work.id, state: againState(type) });
              if (res) onDone?.(res, "again");
            }}
          >
            {againLabel(type)}
          </Button>
        )}
        {showDetails && (
          <Button asChild size="sm" variant="ghost">
            <Link to={`/activity/sessions/${session.id}`} aria-label={`${session.can_edit ? "Dates and details" : "Details"}: ${session.work.title} (${who})`}>
              {session.can_edit ? "Dates and details" : "Details"}
            </Link>
          </Button>
        )}
      </div>
    </div>
  );
}

/** "Marked finished. Add the date" after a one-click move: a pointer, never a silent default. */
export function DoneNotice({ res, onDismiss }: { res: ActivitySessionResponse | null; onDismiss: () => void }) {
  if (!res) return null;
  const needsDate = isTerminal(res.state) && !res.completed_on;
  return (
    <Alert>
      <p>
        Saved for {res.person.display_name}.{" "}
        {needsDate ? "No finish date was recorded." : null}
      </p>
      <div className="mt-1 flex flex-wrap gap-2">
        <Link className={tapLink} to={`/activity/sessions/${res.id}`}>
          {needsDate ? "Add the date" : "Dates and details"}
        </Link>
        <button type="button" className="min-h-11 min-w-11 underline" onClick={onDismiss}>
          Dismiss
        </button>
      </div>
    </Alert>
  );
}
