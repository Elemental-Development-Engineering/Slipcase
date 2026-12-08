import { queryKeys } from "@/lib/api/query-keys";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { keepPreviousData, useQueries, useQuery } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { activityApi, type ActivitySession, type ActivitySessionResponse, type ActivitySummary, type PersonActivityQuery } from "@/lib/api/activity";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { CoverTile } from "@/components/ui/cover-tile";
import { useRouteTabs } from "@/components/ui/route-tabs";
import { useAuth } from "@/features/auth/auth";
import { useUrlParams } from "@/lib/url-params";
import { WORK_TYPES, labelOf } from "@/lib/labels";
import { contextText, datesText, IN_PROGRESS_STATES, stateLabel } from "./model";
import { ProfilePills } from "./ProfileSelect";
import { EVERYONE, useProfileChoice, type Profile } from "./profiles";
import { DoneNotice, SessionActions } from "./session-ui";

const TIMELINE_PAGE = 50;
const TABS = ["in_progress", "up_next", "completed", "timeline"] as const;

const personQuery = (personId: string, q: PersonActivityQuery) => ({
  queryKey: queryKeys.activity.person(personId, q),
  queryFn: () => activityApi.personActivity(personId, q),
  retry: false,
});

const CURRENT: PersonActivityQuery = { state: IN_PROGRESS_STATES.join(","), current: true, limit: 200 };
const PLANNED: PersonActivityQuery = { state: "WANT_TO_READ,PLAN_TO_WATCH", current: true, limit: 200 };

function SessionRow({ s, onDone, actions = true }: { s: ActivitySession; onDone?: (r: ActivitySessionResponse) => void; actions?: boolean }) {
  const ctx = contextText(s);
  return (
    <li className="flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-3">
      <div className="flex items-start gap-3">
        <CoverTile size="xs" decorative title={s.work.title} type={s.work.type} cover={s.work.cover} />
        <div className="min-w-0 wrap-anywhere">
          <Link className="inline-flex min-h-11 min-w-11 items-center font-serif text-lg leading-snug underline" to={`/works/${s.work.id}`}>
            {s.work.title}
          </Link>
          <p className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span className="rounded-full border bg-muted px-2 py-0.5 font-medium text-foreground">{stateLabel(s.state, s.work.type)}</span>
            {labelOf(WORK_TYPES, s.work.type)}
          </p>
          <p className="mt-1.5 text-sm text-muted-foreground">
            {datesText(s)}
            {ctx ? ` · ${ctx}` : ""}
            {!s.is_current ? " · earlier session" : ""}
          </p>
        </div>
      </div>
      {actions && <SessionActions session={s} onDone={onDone} />}
    </li>
  );
}

function SessionList({ label, items, empty, onDone, actions }: { label: string; items: ActivitySession[]; empty: string; onDone?: (r: ActivitySessionResponse) => void; actions?: boolean }) {
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return (
    <ul className="grid gap-3 sm:grid-cols-2" aria-label={label}>
      {items.map((s) => (
        <SessionRow key={s.id} s={s} onDone={onDone} actions={actions} />
      ))}
    </ul>
  );
}

function Stats({ summary }: { summary: ActivitySummary }) {
  const c = summary.current;
  const items = [
    { label: "In progress", n: c.reading + c.watching, subtitle: c.paused > 0 ? `${c.paused} paused` : null },
    { label: `Done in ${summary.year}`, n: summary.completed_this_year.read + summary.completed_this_year.watch },
    { label: "Up next", n: c.want_to_read + c.plan_to_watch },
  ];
  return (
    <dl className="grid grid-cols-3 gap-2" aria-label="Summary">
      {items.map((i) => (
        <div key={i.label} className="min-w-0 rounded-xl border bg-card px-2.5 py-2">
          <dt className="text-xs text-muted-foreground">{i.label}</dt>
          <dd className="font-serif text-xl tabular-nums">{i.n}</dd>
          {i.subtitle && <dd className="text-xs text-muted-foreground">{i.subtitle}</dd>}
        </div>
      ))}
    </dl>
  );
}

function loadError(e: unknown): string {
  if (e instanceof ApiError && e.status === 403) return "This person's activity is not shared with you.";
  return "Could not load this activity.";
}

/** One person's activity: summary, in progress, completed this year, planned, and the full timeline. */
function PersonActivity({ profile }: { profile: Profile }) {
  const id = profile.person_id;
  const tabs = useRouteTabs(TABS, "in_progress");
  const [offset, setOffset] = useState(0);
  const [done, setDone] = useState<ActivitySessionResponse | null>(null);
  const timeline = useQuery({ ...personQuery(id, { limit: TIMELINE_PAGE, offset }), placeholderData: keepPreviousData });
  const current = useQuery(personQuery(id, CURRENT));
  const planned = useQuery(personQuery(id, PLANNED));
  const year = timeline.data?.summary.year;
  const completed = useQuery({ ...personQuery(id, { state: "COMPLETED", completed_year: year ?? 0, limit: 200 }), enabled: year !== undefined });

  if (timeline.isError) return <Alert variant="danger">{loadError(timeline.error)}</Alert>;
  if (!timeline.data) return <p className="text-sm text-muted-foreground">Loading…</p>;
  const { summary } = timeline.data;
  const viewOnly = timeline.data.permission === "view";
  const name = timeline.data.person.display_name;
  // An inactive person takes no new activity or edits (A18): their history is read-only.
  const actions = !profile.inactive;
  const completedCount = summary.completed_this_year.read + summary.completed_this_year.watch;
  return (
    <div className="flex flex-col gap-4">
      {profile.inactive ? <Alert>{name} is inactive. Their history is shown read-only; nothing can be logged or changed for them.</Alert> : viewOnly && <Alert>You can see {name}'s activity but not change it.</Alert>}
      <Stats summary={summary} />
      <DoneNotice res={done} onDismiss={() => setDone(null)} />
      {tabs.navigation([
        { id: "in_progress", label: "In progress", count: summary.current.reading + summary.current.watching + summary.current.paused },
        { id: "up_next", label: "Up next", count: summary.current.want_to_read + summary.current.plan_to_watch },
        { id: "completed", label: `Done in ${summary.year}`, count: completedCount },
        { id: "timeline", label: "Timeline", count: timeline.data.total },
      ], "Activity sections", true)}
      {tabs.panel("in_progress",
        current.isError ? <Alert variant="danger">{loadError(current.error)}</Alert> : current.data ? <SessionList label="In progress" items={current.data.items} empty="Nothing in progress." onDone={setDone} actions={actions} /> : null,
      )}
      {tabs.panel("up_next",
        planned.isError ? <Alert variant="danger">{loadError(planned.error)}</Alert> : planned.data ? <SessionList label="Planned" items={planned.data.items} empty="Nothing planned." onDone={setDone} actions={actions} /> : null,
      )}
      {tabs.panel("completed", <div className="flex flex-col gap-2">
        {completed.isError ? <Alert variant="danger">{loadError(completed.error)}</Alert> : completed.data && (
          <SessionList label={`Completed in ${summary.year}`} items={completed.data.items} empty={`Nothing with a ${summary.year} finish date yet.`} onDone={setDone} actions={actions} />
        )}
        <p className="text-xs text-muted-foreground">Titles marked finished without a date are in the timeline, not in this count.</p>
      </div>)}
      {tabs.panel("timeline", <div className="flex flex-col gap-2">
        <SessionList label="Timeline" items={timeline.data.items} empty={`Nothing logged for ${name} yet. Open a title in the library to log it.`} actions={false} />
        {timeline.data.total > TIMELINE_PAGE && (
          <nav aria-label="Timeline pages" className="flex items-center justify-between gap-2">
            <Button variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - TIMELINE_PAGE))}>
              Newer
            </Button>
            <span className="text-sm text-muted-foreground">
              {offset + 1}–{Math.min(offset + TIMELINE_PAGE, timeline.data.total)} of {timeline.data.total}
            </span>
            <Button variant="outline" disabled={offset + TIMELINE_PAGE >= timeline.data.total} onClick={() => setOffset(offset + TIMELINE_PAGE)}>
              Older
            </Button>
          </nav>
        )}
      </div>)}
    </div>
  );
}

/** Household view: every permitted person, each clearly labelled, and nobody else. */
function Household({ profiles, onOpen }: { profiles: Profile[]; onOpen: (id: string) => void }) {
  const results = useQueries({ queries: profiles.map((p) => personQuery(p.person_id, CURRENT)) });
  return (
    <ul className="flex flex-col gap-4" aria-label="Household">
      {profiles.map((p, i) => {
        const r = results[i]!;
        const s = r.data?.summary;
        return (
          <li key={p.person_id} className="flex flex-col gap-2 rounded-xl border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="min-w-0 font-serif text-lg wrap-anywhere">
                {p.display_name}
                {p.inactive && <span className="text-xs font-normal text-muted-foreground"> (inactive)</span>}
              </h2>
              <Button variant="outline" size="sm" onClick={() => onOpen(p.person_id)} aria-label={`Open ${p.display_name}'s activity`}>
                Open
              </Button>
            </div>
            {r.isError && <Alert variant="danger">{loadError(r.error)}</Alert>}
            {s && (
              <p className="text-sm text-muted-foreground">
                {s.current.reading + s.current.watching} in progress · {s.current.want_to_read + s.current.plan_to_watch} planned · {s.completed_this_year.read + s.completed_this_year.watch} completed in {s.year}
              </p>
            )}
            {r.data && <SessionList label={`${p.display_name}: in progress`} items={r.data.items} empty="Nothing in progress." actions={!p.inactive} />}
          </li>
        );
      })}
    </ul>
  );
}

export function ActivityPage() {
  const { me } = useAuth();
  const choice = useProfileChoice({ allowEveryone: true, includeInactive: true });
  const [params, setParams] = useUrlParams();
  const fromUrl = params.get("person");

  // `?person=` (the contract's Activity link) wins once, and becomes the remembered choice; it is
  // tried again when the inactive granted people arrive (they load after `/auth/me`).
  useEffect(() => {
    if (fromUrl && fromUrl !== choice.choice) choice.select(fromUrl);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fromUrl, choice.profiles.length]);

  const select = (v: string) => {
    choice.select(v);
    setParams((cur) => {
      const next = new URLSearchParams(cur);
      next.set("person", v);
      return next;
    }, { replace: true });
  };

  if (!me?.effective_scopes.includes("activity:read")) return <Alert>Activity is not available to this account.</Alert>;
  const profiles = choice.profiles;
  return (
    <div className="flex flex-col gap-4">
      <h1 className="font-serif text-2xl">Activity</h1>
      {profiles.length === 0 ? (
        <Alert>
          No reading profile is shared with you yet. An admin can link your account to a person, or give you access to one, under Settings, People and accounts.
        </Alert>
      ) : (
        <>
          <ProfilePills label="Whose activity" profiles={profiles} value={choice.choice ?? ""} onChange={select} everyone />
          {choice.choice === EVERYONE ? <Household profiles={profiles} onOpen={select} /> : choice.person && <PersonActivity key={choice.person.person_id} profile={choice.person} />}
        </>
      )}
    </div>
  );
}
