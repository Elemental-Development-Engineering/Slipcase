import { useId, useReducer, type ReactNode } from "react";
import { Link, useOutletContext } from "react-router";
import { skipToken, useQuery } from "@tanstack/react-query";
import { ArrowRight, ClipboardCheck, LibraryBig, Plus, ScanBarcode } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { CoverTile } from "@/components/ui/cover-tile";
import { IN_PROGRESS_STATES, PLANNED_STATES, datesText, stateLabel } from "@/features/activity/model";
import { primaryProfileId } from "@/features/activity/profiles";
import { DoneNotice, FailureAlert, useActivityWrites } from "@/features/activity/session-ui";
import { useAuth } from "@/features/auth/auth";
import { activityApi, type ActivitySession, type ActivitySessionResponse, type PersonActivityQuery } from "@/lib/api/activity";
import { m2 } from "@/lib/api/m2";
import { queryKeys } from "@/lib/api/query-keys";
import type { SearchParams, WorkRef } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const RECENT: SearchParams = { sort: "-created_at", limit: 12 };
const OWNED: SearchParams = { owned: true, limit: 1 };
const NEEDS_CHECK: SearchParams = { metadata_state: "NEEDS_VERIFICATION", limit: 1 };
const CURRENT: PersonActivityQuery = { current: true, state: IN_PROGRESS_STATES.join(","), limit: 12 };
const PLANNED: PersonActivityQuery = { current: true, state: [...PLANNED_STATES].join(","), limit: 12 };

const shelfRow = "no-scrollbar flex snap-x gap-3 overflow-x-auto overscroll-x-contain p-1";

function PulseCard({ label, to, count, pending }: { label: string; to: string; count?: number; pending: boolean }) {
  return (
    <Link
      to={to}
      aria-busy={pending || undefined}
      className="flex min-h-11 min-w-11 flex-col justify-between gap-1 rounded-xl border bg-card p-2.5 shadow-xs hover:border-accent sm:p-3"
    >
      <span className="text-xs leading-snug font-medium text-muted-foreground">{label}</span>{" "}
      <span className="text-xl leading-none font-semibold tabular-nums sm:text-2xl">
        {count ?? (pending ? <span aria-hidden className="block h-5 w-8 animate-pulse rounded-sm bg-muted sm:h-6" /> : "—")}
      </span>
    </Link>
  );
}

function Shelf({ title, browse, children }: { title: string; browse?: { label: string; to: string }; children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="min-w-0">
      <header className="mb-2 flex items-center justify-between gap-2 border-b">
        <h2 id={id} className="py-2 font-serif text-lg leading-snug font-semibold sm:text-2xl">{title}</h2>
        {browse && (
          <Link to={browse.to} className="inline-flex min-h-11 min-w-11 shrink-0 items-center gap-1 rounded-md text-xs font-medium text-accent underline-offset-4 hover:underline sm:text-sm">
            {browse.label}
            <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        )}
      </header>
      {children}
    </section>
  );
}

function ShelfLoading({ wide = false }: { wide?: boolean }) {
  return (
    <div role="status">
      <span className="sr-only">Loading shelf…</span>
      <div aria-hidden className={cn(shelfRow, "overflow-hidden")}>
        {[1, 2, 3, 4, 5].map((key) => (
          <div key={key} className={cn("shrink-0 animate-pulse rounded-xl border bg-muted", wide ? "h-36 w-64 sm:w-72" : "aspect-2/3 w-28 sm:w-32")} />
        ))}
      </div>
    </div>
  );
}

function ShelfCover({ work, creator, year, owned }: { work: WorkRef; creator?: string; year?: number | null; owned?: number }) {
  return (
    <li className="w-28 shrink-0 snap-start sm:w-32">
      <Link to={`/works/${work.id}`} className="group block min-h-11 min-w-11 rounded-lg">
        <div className="relative">
          <CoverTile className="w-full" decorative title={work.title} type={work.type} cover={work.cover} creator={creator} year={year} />
          {!!owned && (
            <span className="absolute top-1.5 right-1.5 rounded-full border bg-card px-1.5 py-0.5 text-xs font-medium tabular-nums">
              <span aria-hidden>{owned}×</span>
              <span className="sr-only">{owned} owned</span>
            </span>
          )}
        </div>
        <div className="mt-2">
          <span className="line-clamp-2 font-serif text-sm leading-snug font-semibold wrap-anywhere underline-offset-2 group-hover:underline">
            {work.title}
          </span>
          {creator && <span className="mt-0.5 block truncate text-xs text-muted-foreground">{creator}</span>}
        </div>
      </Link>
    </li>
  );
}

function ContinueCard({ session, onDone }: { session: ActivitySession; onDone: (res: ActivitySessionResponse) => void }) {
  const writes = useActivityWrites();
  const { work } = session;
  return (
    <li className="flex w-64 shrink-0 snap-start flex-col gap-2 rounded-xl border bg-card p-3 shadow-xs sm:w-72">
      <div className="flex flex-1 items-start gap-3">
        <CoverTile size="sm" decorative title={work.title} type={work.type} cover={work.cover} />
        <div className="flex min-w-0 flex-1 flex-col items-start">
          <Link to={`/works/${work.id}`} className="flex min-h-11 min-w-11 max-w-full items-center rounded-sm font-serif text-base leading-snug font-semibold wrap-anywhere underline-offset-2 hover:underline">
            <span className="line-clamp-2">{work.title}</span>
          </Link>
          <p className="text-xs font-medium text-accent">{stateLabel(session.state, work.type)}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{datesText(session)}</p>
          {session.can_edit && session.allowed_transitions.includes("COMPLETED") && (
            <Button
              size="sm"
              variant="outline"
              className="mt-2"
              aria-label={`Finish: ${work.title}`}
              disabled={writes.busy}
              onClick={async () => {
                const res = await writes.patch(session, { state: "COMPLETED" });
                if (res) onDone(res);
              }}
            >
              Finish
            </Button>
          )}
        </div>
      </div>
      <FailureAlert failure={writes.failure} />
    </li>
  );
}

function EmptyShelf({ canWriteCatalog }: { canWriteCatalog: boolean }) {
  return (
    <div className="rounded-xl border bg-card p-4 sm:p-6">
      <span className="mb-3 inline-flex size-10 items-center justify-center rounded-xl bg-accent-soft text-accent">
        <LibraryBig className="size-5" aria-hidden />
      </span>
      <h3 className="font-serif text-lg font-semibold">Your shelf is ready</h3>
      <p className="mt-1 max-w-md text-sm text-muted-foreground">
        Slipcase keeps your household’s books, films, and TV series together, with a reading and watching history for each person.
      </p>
      {canWriteCatalog && (
        <div className="mt-4 flex flex-wrap gap-2">
          <Button asChild><Link to="/scan"><ScanBarcode className="size-4" aria-hidden /> Scan a barcode</Link></Button>
          <Button asChild variant="outline"><Link to="/add"><Plus className="size-4" aria-hidden /> Add your first title</Link></Button>
        </div>
      )}
    </div>
  );
}

type FinishNotice = { kind: "idle" } | { kind: "saved"; session: ActivitySessionResponse };

function focusFinishNotice(node: HTMLDivElement | null) {
  // A finished session can leave the shelf while its Finish button has focus.
  if (node && document.activeElement === document.body) node.focus();
}

export function HomePage() {
  const { me, canReview, canWriteCatalog } = useAuth();
  const { pending } = useOutletContext<{ pending: number }>();
  const personId = me?.effective_scopes.includes("activity:read")
    ? primaryProfileId(me.profiles, me.user?.person_id)
    : null;
  const recent = useQuery({ queryKey: queryKeys.library.search(RECENT), queryFn: () => m2.searchWorks(RECENT), retry: false });
  const owned = useQuery({ queryKey: queryKeys.library.search(OWNED), queryFn: () => m2.searchWorks(OWNED), retry: false });
  const needsCheck = useQuery({
    queryKey: queryKeys.library.search(NEEDS_CHECK),
    queryFn: () => m2.searchWorks(NEEDS_CHECK),
    enabled: !personId,
    retry: false,
  });
  const current = useQuery({
    queryKey: queryKeys.activity.person(personId ?? "", CURRENT),
    queryFn: personId ? () => activityApi.personActivity(personId, CURRENT) : skipToken,
    retry: false,
  });
  const planned = useQuery({
    queryKey: queryKeys.activity.person(personId ?? "", PLANNED),
    queryFn: personId ? () => activityApi.personActivity(personId, PLANNED) : skipToken,
    retry: false,
  });
  const [done, setDone] = useReducer((_: FinishNotice, next: FinishNotice) => next, { kind: "idle" });
  const summary = current.data?.summary ?? planned.data?.summary;
  const canShowCurrent = personId && (current.isPending || current.isError || !!current.data?.items.length);
  const canShowPlanned = personId && (planned.isPending || planned.isError || !!planned.data?.items.length);

  return (
    <div className="flex min-w-0 flex-col gap-5 sm:gap-7">
      <h1 className="sr-only">Home</h1>
      <div className="grid grid-cols-3 gap-2">
        <PulseCard label="Owned" to="/library?owned=true" count={owned.data?.total} pending={owned.isPending} />
        {personId ? (
          <>
            <PulseCard label="In progress" to="/activity" count={summary ? summary.current.reading + summary.current.watching : undefined} pending={!summary && current.isPending} />
            <PulseCard
              label={summary ? `Done in ${summary.year}` : "Done this year"}
              to="/activity"
              count={summary ? summary.completed_this_year.read + summary.completed_this_year.watch : undefined}
              pending={!summary && current.isPending}
            />
          </>
        ) : (
          <>
            <PulseCard label="Works" to="/library" count={recent.data?.total} pending={recent.isPending} />
            <PulseCard label="Needs check" to="/library?metadata_state=NEEDS_VERIFICATION" count={needsCheck.data?.total} pending={needsCheck.isPending} />
          </>
        )}
      </div>
      {(owned.isError || (!personId && needsCheck.isError)) && <Alert variant="danger">Could not load all catalog counts.</Alert>}

      {canReview && pending > 0 && (
        <Link to="/review" className="flex min-h-11 min-w-11 items-center gap-2 rounded-lg border border-l-4 border-l-accent bg-accent-soft px-3 py-2 text-sm font-medium hover:bg-card">
          <ClipboardCheck className="size-5 shrink-0 text-accent" aria-hidden />
          <span>{pending} waiting for review</span>
          <ArrowRight className="ml-auto size-4 shrink-0 text-accent" aria-hidden />
        </Link>
      )}

      {done.kind === "saved" && (
        <div ref={focusFinishNotice} tabIndex={-1} className="scroll-mt-16 rounded-xl">
          <DoneNotice res={done.session} onDismiss={() => setDone({ kind: "idle" })} />
        </div>
      )}
      {canShowCurrent && (
        <Shelf title="Continue reading & watching" browse={{ label: "See all", to: "/activity" }}>
          {current.isError && <Alert variant="danger">Could not load activity in progress.</Alert>}
          {current.isPending && <ShelfLoading wide />}
          {!!current.data?.items.length && (
            <ul className={shelfRow} role="list">
              {current.data.items.map((session) => (
                <ContinueCard key={session.id} session={session} onDone={(result) => setDone({ kind: "saved", session: result })} />
              ))}
            </ul>
          )}
        </Shelf>
      )}

      <Shelf title="Recently added" browse={{ label: "Browse library", to: "/library" }}>
        {recent.isError && <Alert variant="danger">Could not load recently added titles.</Alert>}
        {recent.isPending && <ShelfLoading />}
        {recent.data?.total === 0 && <EmptyShelf canWriteCatalog={canWriteCatalog} />}
        {!!recent.data?.items.length && (
          <ul className={shelfRow} role="list">
            {recent.data.items.map((work) => (
              <ShelfCover key={work.id} work={work} creator={work.creators[0]?.name} year={work.original_year} owned={work.owned_holding_count} />
            ))}
          </ul>
        )}
      </Shelf>

      {canShowPlanned && (
        <Shelf title="Up next">
          {planned.isError && <Alert variant="danger">Could not load planned activity.</Alert>}
          {planned.isPending && <ShelfLoading />}
          {!!planned.data?.items.length && (
            <ul className={shelfRow} role="list">
              {planned.data.items.map((session) => <ShelfCover key={session.id} work={session.work} />)}
            </ul>
          )}
        </Shelf>
      )}
    </div>
  );
}
