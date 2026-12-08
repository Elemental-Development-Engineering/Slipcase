import { queryKeys } from "@/lib/api/query-keys";
import { useReducer, useState } from "react";
import { Link, useParams } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { activityApi } from "@/lib/api/activity";
import { m2 } from "@/lib/api/m2";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { CoverTile } from "@/components/ui/cover-tile";
import { Sheet } from "@/components/ui/sheet";
import { tapLink } from "@/lib/utils";
import { WORK_TYPES, labelOf } from "@/lib/labels";
import { contextText, formatDay, SERIES_NOTE, stateLabel } from "./model";
import { EditSessionForm } from "./session-form";
import { DoneNotice, FailureAlert, SessionActions, sessionKey, useActivityWrites } from "./session-ui";
import type { ActivitySessionResponse } from "@/lib/api/activity";

type Editor = { kind: "closed" } | { kind: "edit" };

function editorReducer(state: Editor, action: "open" | "close"): Editor {
  if (action === "open" && state.kind === "closed") return { kind: "edit" };
  if (action === "close" && state.kind === "edit") return { kind: "closed" };
  return state;
}

/** One session: its state, dates and context, the allowed moves, and corrections (A10). */
export function SessionPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: sessionKey(id), queryFn: () => activityApi.getSession(id), retry: false });
  const workId = q.data?.work.id;
  const work = useQuery({ queryKey: queryKeys.work.detail(workId), queryFn: () => m2.getWork(workId!), enabled: !!workId, retry: false });
  const [editor, dispatch] = useReducer(editorReducer, { kind: "closed" });
  const [done, setDone] = useState<ActivitySessionResponse | null>(null);
  const w = useActivityWrites();
  const closeEditor = () => {
    if (w.busy) return;
    dispatch("close");
    w.clear();
  };

  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <Alert variant="danger">
        {missing ? "That session does not exist, or it is not shared with you." : "Could not load this session."}{" "}
        <Link className={tapLink} to="/activity">
          Back to activity
        </Link>
      </Alert>
    );
  }
  const s = q.data;
  const type = s.work.type;
  const ctx = contextText(s);
  return (
    <article className="flex flex-col gap-4">
      <Link to="/activity" className="inline-flex min-h-11 items-center self-start text-sm text-muted-foreground underline">
        Activity
      </Link>
      <header className="flex items-start gap-4">
        <CoverTile size="sm" decorative title={s.work.title} type={type} cover={s.work.cover} />
        <div className="min-w-0 wrap-anywhere">
          <h1 className="font-serif text-3xl leading-tight">
            {s.person.display_name}: {stateLabel(s.state, type)}
          </h1>
          <p className="text-sm">
            <Link className={tapLink} to={`/works/${s.work.id}`}>
              {s.work.title}
            </Link>{" "}
            <span className="text-muted-foreground">({labelOf(WORK_TYPES, type)})</span>
          </p>
          {s.tracking_level === "SERIES" && <p className="mt-1 text-sm text-muted-foreground">{SERIES_NOTE}</p>}
        </div>
      </header>

      <dl className="grid gap-x-4 gap-y-1 rounded-2xl border bg-card p-4 text-sm wrap-anywhere max-sm:[&>dd+dt]:mt-2 sm:grid-cols-[10rem_minmax(0,1fr)] sm:gap-y-3">
        <dt className="font-medium">Started</dt>
        <dd>{s.started_on ? formatDay(s.started_on) : "Not recorded"}</dd>
        <dt className="font-medium">{s.state === "COMPLETED" ? "Finished" : "Ended"}</dt>
        <dd>{s.completed_on ? formatDay(s.completed_on) : "Not recorded"}</dd>
        <dt className="font-medium">Copy or edition</dt>
        <dd>{ctx ?? "None (not tied to a copy)"}</dd>
        {s.external_reference_url && (
          <>
            <dt className="font-medium">Link</dt>
            <dd className="break-all">{s.external_reference_url}</dd>
          </>
        )}
        <dt className="font-medium">Status</dt>
        <dd>{s.is_current ? "The current session for this title" : "An earlier session (kept in the history)"}</dd>
      </dl>

      <DoneNotice res={done && done.id !== s.id ? done : null} onDismiss={() => setDone(null)} />
      <SessionActions session={s} showDetails={false} onDone={(res) => setDone(res)} />

      {s.can_edit && (
        <>
          <Button variant="outline" className="self-start" aria-haspopup="dialog" onClick={() => dispatch("open")}>
            Correct dates or copy
          </Button>
          <Sheet open={editor.kind === "edit"} title="Edit dates and details" onClose={closeEditor}>
            {work.data ? (
              <div className="flex flex-col gap-3">
                {!w.failure?.fields && <FailureAlert failure={w.failure} />}
                <EditSessionForm
                  key={s.revision}
                  session={s}
                  work={work.data}
                  busy={w.busy}
                  serverErrors={w.failure?.fields ?? {}}
                  onCancel={closeEditor}
                  onSubmit={async (body) => {
                    const res = await w.patch(s, body);
                    if (res) dispatch("close");
                  }}
                />
              </div>
            ) : work.isError ? (
              <Alert variant="danger">Could not load the title's copies.</Alert>
            ) : (
              <p className="text-sm text-muted-foreground">Loading…</p>
            )}
          </Sheet>
        </>
      )}
      <p className="text-xs text-muted-foreground">
        Logged by {s.created_by}
        {s.modified_by !== s.created_by ? `, last changed by ${s.modified_by}` : ""}.
      </p>
    </article>
  );
}
