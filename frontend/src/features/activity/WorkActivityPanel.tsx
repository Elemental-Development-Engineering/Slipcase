import { queryKeys } from "@/lib/api/query-keys";
import { useId, useState } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { activityApi, type ActivitySession, type ActivitySessionResponse, type WorkActivityEntry } from "@/lib/api/activity";
import type { WorkDetail } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/features/auth/auth";
import { tapLink } from "@/lib/utils";
import { contextText, datesText, formatDay, quickStarts, SERIES_NOTE, stateLabel } from "./model";
import { ProfileSelect } from "./ProfileSelect";
import { useProfileChoice } from "./profiles";
import { LogSessionForm } from "./session-form";
import { DoneNotice, FailureAlert, SessionActions, useActivityWrites } from "./session-ui";

function countsText(e: WorkActivityEntry, type: WorkDetail["type"]): string | null {
  if (e.completed_count === 0) return null;
  const verb = type === "BOOK" ? "Read" : type === "TV_SERIES" ? "Watched the series" : "Watched";
  const times = e.completed_count === 1 ? "once" : e.completed_count === 2 ? "twice" : `${e.completed_count} times`;
  return `${verb} ${times}${e.last_completed_on ? `, last finished ${formatDay(e.last_completed_on)}` : ""}`;
}

/** Every session of one person on this Work, newest first (the reread history). */
function History({ workId, personId }: { workId: string; personId: string }) {
  const q = useQuery({
    queryKey: queryKeys.activity.work(workId, personId),
    queryFn: () => activityApi.listSessions({ work_id: workId, person_id: personId, limit: 200 }),
    retry: false,
  });
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError) return <Alert variant="danger">Could not load the history.</Alert>;
  return (
    <ol className="flex flex-col gap-1" aria-label="All sessions">
      {q.data.items.map((s) => (
        <li key={s.id} className="flex flex-wrap items-center justify-between gap-x-2 border-t pt-1 text-sm">
          <span>
            {stateLabel(s.state, s.work.type)} · {datesText(s)}
            {contextText(s) ? ` · ${contextText(s)}` : ""}
          </span>
          <Link className={tapLink} to={`/activity/sessions/${s.id}`} aria-label={`Session details: ${stateLabel(s.state, s.work.type)}, ${datesText(s)}`}>
            Details
          </Link>
        </li>
      ))}
    </ol>
  );
}

function EntryCard({ entry, work, onDone }: { entry: WorkActivityEntry; work: WorkDetail; onDone: (r: ActivitySessionResponse) => void }) {
  const [open, setOpen] = useState(false);
  const s: ActivitySession = entry.current_session;
  const counts = countsText(entry, work.type);
  const ctx = contextText(s);
  const headingId = useId();
  return (
    <li className="flex flex-col gap-2 rounded-md border bg-card p-3" aria-labelledby={headingId}>
      <div>
        <h3 id={headingId} className="font-medium">
          {entry.person.display_name}
          {!entry.is_active && <span className="text-xs font-normal text-muted-foreground"> (inactive)</span>}
          {entry.permission === "view" && <span className="text-xs font-normal text-muted-foreground"> (view only)</span>}
        </h3>
        <p className="text-sm">
          <span className="font-medium">{stateLabel(s.state, work.type)}</span> · {datesText(s)}
        </p>
        {ctx && <p className="text-sm text-muted-foreground">{ctx}</p>}
        {counts && <p className="text-sm text-muted-foreground">{counts}</p>}
      </div>
      <SessionActions session={s} onDone={onDone} />
      {entry.session_count > 1 && (
        <div>
          <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide history" : `History (${entry.session_count} sessions)`}
          </Button>
          {open && <History workId={work.id} personId={entry.person.id} />}
        </div>
      )}
    </li>
  );
}

/** First log for a person with no session on this Work: one click, or the form for dates and a copy. */
function QuickStart({ work, personId, personName, onDone }: { work: WorkDetail; personId: string; personName: string; onDone: (r: ActivitySessionResponse) => void }) {
  const w = useActivityWrites();
  const [form, setForm] = useState(false);
  const resolved = (res: ActivitySessionResponse) => {
    setForm(false);
    onDone(res);
  };
  const log = async (body: Parameters<typeof w.create>[0]) => {
    const res = await w.create(body);
    if (res) resolved(res);
  };
  // A terminal log can meet an open session logged elsewhere meanwhile (A7): the alert then
  // offers to finish that session or to log this one as a separate past read or watch.
  const failure = <FailureAlert failure={w.failure} writes={w} workType={work.type} onResolved={resolved} />;
  return (
    <div className="flex flex-col gap-2 rounded-md border border-dashed p-3">
      <p className="text-sm">Nothing logged for {personName} yet.</p>
      {!form && failure}
      {form ? (
        <>
          {!w.failure?.fields && failure}
          <LogSessionForm
            work={work}
            personName={personName}
            busy={w.busy}
            serverErrors={w.failure?.fields ?? {}}
            onCancel={() => {
              setForm(false);
              w.clear();
            }}
            onSubmit={(body) => void log({ ...body, person_id: personId, work_id: work.id })}
          />
        </>
      ) : (
        <div className="flex flex-wrap gap-2">
          {quickStarts(work.type).map((q) => (
            <Button key={q.state} size="sm" variant={q.state === "COMPLETED" ? "default" : "outline"} disabled={w.busy} onClick={() => void log({ person_id: personId, work_id: work.id, state: q.state })}>
              {q.label}
            </Button>
          ))}
          <Button size="sm" variant="ghost" onClick={() => setForm(true)}>
            Log with dates or a copy
          </Button>
        </div>
      )}
    </div>
  );
}

/**
 * Work detail: each permitted person's activity on this Work (`WorkDetail.activity`, A15), with the
 * one-click moves the server allows, rereads, and a first log for the chosen profile. Ownership is
 * not needed (INV-17): a Work with no copies is logged the same way.
 */
export function WorkActivityPanel({ work }: { work: WorkDetail }) {
  const { me } = useAuth();
  const choice = useProfileChoice();
  const [done, setDone] = useState<ActivitySessionResponse | null>(null);
  const headingId = useId();
  if (!me?.effective_scopes.includes("activity:read") || work.activity === null) return null;
  const entries = work.activity ?? [];
  const canWrite = me.effective_scopes.includes("activity:write");
  const editable = canWrite ? choice.editable : [];
  const logFor = choice.person?.permission === "edit" && canWrite ? choice.person : (editable[0] ?? null);
  if (entries.length === 0 && !logFor) return null;

  const mine = logFor ? entries.find((e) => e.person.id === logFor.person_id) : undefined;
  // The chosen person first, then everyone else the user may view, by name.
  const ordered = [...entries].sort((a, b) => (a.person.id === logFor?.person_id ? -1 : b.person.id === logFor?.person_id ? 1 : 0));
  const title = work.type === "BOOK" ? "Reading" : "Watching";
  return (
    <section className="flex flex-col gap-3" aria-labelledby={headingId}>
      <h2 id={headingId} className="text-lg font-medium">
        {title}
      </h2>
      {work.type === "TV_SERIES" && <p className="text-sm text-muted-foreground">{SERIES_NOTE}</p>}
      {work.owned_holding_count === 0 && entries.length === 0 && <p className="text-sm text-muted-foreground">No copy is owned; you can still log it (borrowed, library or streaming).</p>}
      {editable.length > 1 && logFor && <ProfileSelect label="Logging for" profiles={editable} value={logFor.person_id} onChange={choice.select} />}
      <DoneNotice res={done} onDismiss={() => setDone(null)} />
      {logFor && !mine && <QuickStart key={logFor.person_id} work={work} personId={logFor.person_id} personName={logFor.display_name} onDone={setDone} />}
      {ordered.length > 0 && (
        <ul className="flex flex-col gap-3">
          {ordered.map((e) => (
            <EntryCard key={e.person.id} entry={e} work={work} onDone={setDone} />
          ))}
        </ul>
      )}
    </section>
  );
}
