import { Link } from "react-router";
import { CoverTile } from "@/components/ui/cover-tile";
import type { WorkSummary } from "@/lib/api/types";
import type { LibraryViewMode } from "@/lib/display";
import { MATCHED_ON_LABELS, METADATA_STATES, WORK_TYPES, labelOf } from "@/lib/labels";
import { cn, tapLink } from "@/lib/utils";

type CardView = Exclude<LibraryViewMode, "table">;

const layouts = {
  cozy: "grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4",
  compact: "grid grid-cols-3 gap-2.5 sm:grid-cols-4 lg:grid-cols-6",
  list: "flex flex-col gap-2",
} satisfies Record<CardView, string>;

const workLink = "group min-h-11 min-w-11 rounded-xl scroll-mt-44 lg:scroll-mt-20";

function ownedLine(work: WorkSummary, names: Map<string, string>): string | null {
  return work.owned_formats.length ? work.owned_formats.map((code) => names.get(code) ?? code).join(", ") : null;
}

function matchedLine(work: WorkSummary) {
  return work.matched_on.map((match) => MATCHED_ON_LABELS[match]).join(", ");
}

function releaseCount(work: WorkSummary) {
  return `${work.release_count} ${work.release_count === 1 ? "release" : "releases"}`;
}

export function WorkCard({ work, names, view = "cozy", searching = true }: {
  work: WorkSummary;
  names: Map<string, string>;
  view?: CardView;
  searching?: boolean;
}) {
  const creator = work.creators[0]?.name;
  const coverProps = { title: work.title, type: work.type, cover: work.cover, creator, year: work.original_year, decorative: true };
  const state = work.metadata_state === "VERIFIED" ? null : labelOf(METADATA_STATES, work.metadata_state);
  const formats = ownedLine(work, names);
  const matched = searching && matchedLine(work);
  const owned = work.owned_holding_count;
  const to = `/works/${work.id}`;

  if (view === "list") {
    return (
      <li className="min-w-0">
        <Link to={to} className={cn(workLink, "flex items-center gap-3 border bg-card p-2.5 hover:border-accent hover:bg-muted")}>
          <CoverTile size="xs" {...coverProps} />
          <div className="min-w-0 flex-1 space-y-0.5 wrap-anywhere">
            <span className="block font-serif text-base leading-snug font-semibold group-hover:text-accent">{work.title}</span>
            <span className="block text-xs text-muted-foreground">
              {[labelOf(WORK_TYPES, work.type), work.original_year, state].filter(Boolean).join(" · ")}
            </span>
            {creator && <span className="block text-sm text-muted-foreground">{work.creators.map((person) => person.name).join(", ")}</span>}
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1 pt-0.5 text-xs text-muted-foreground">
              <span className="rounded-full bg-muted px-2 py-0.5 text-foreground">
                {owned > 0 ? `Owned: ${owned}` : "Not owned"}{formats && ` · ${formats}`}
              </span>
              <span>{releaseCount(work)}</span>
            </span>
            {matched && <span className="block text-xs text-muted-foreground">Matched on {matched}</span>}
          </div>
        </Link>
      </li>
    );
  }

  const compact = view === "compact";
  return (
    <li className="min-w-0">
      <Link to={to} className={cn(workLink, "flex h-full flex-col gap-1.5")}>
        <div className="relative rounded-lg transition-shadow group-hover:ring-2 group-hover:ring-accent">
          <CoverTile className="w-full" size={compact ? "sm" : "md"} {...coverProps} />
          <span className="absolute top-1.5 right-1.5 max-w-[calc(100%-0.75rem)] rounded-full bg-black/80 px-1.5 py-0.5 text-center text-[10px] leading-tight font-semibold text-white tabular-nums sm:text-xs">
            {owned > 0 ? <><span aria-hidden>{owned}×</span><span className="sr-only">Owned: {owned}</span></> : "Not owned"}
          </span>
          {state && (
            <span className="absolute bottom-1.5 left-1.5 flex size-4 items-center justify-center rounded-full bg-black/80" title={state}>
              <span className="size-2 rounded-full bg-amber-400" aria-hidden />
              <span className="sr-only">{state}</span>
            </span>
          )}
        </div>
        <div className="min-w-0 space-y-0.5 pb-1">
          <span className={cn("line-clamp-2 font-serif leading-snug font-semibold wrap-anywhere group-hover:text-accent", compact ? "text-xs sm:text-sm" : "text-sm sm:text-base")}>
            {work.title}
          </span>
          {creator && <span className="block truncate text-xs text-muted-foreground">{creator}</span>}
          {!compact && (
            <>
              <span className="line-clamp-2 text-xs wrap-anywhere text-muted-foreground">{formats && `${formats} · `}{releaseCount(work)}</span>
              {matched && <span className="block text-xs text-muted-foreground">Matched on {matched}</span>}
            </>
          )}
        </div>
      </Link>
    </li>
  );
}

function WorkTable({ items, names, searching }: { items: WorkSummary[]; names: Map<string, string>; searching: boolean }) {
  return (
    <div className="min-w-0 overflow-x-auto overscroll-x-contain rounded-xl border bg-card" role="region" aria-label="Library table" tabIndex={0}>
      <table className="w-full min-w-[40rem] text-left text-sm">
        <caption className="sr-only">Works</caption>
        <thead className="bg-muted text-xs text-muted-foreground">
          <tr>
            {["Title", "Type", "Year", "Creators", "Owned formats", "Copies", "Matched on"].map((label) => (
              <th key={label} scope="col" className="px-3 py-2.5 font-semibold">{label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((work) => (
            <tr key={work.id} className="border-t align-middle hover:bg-muted">
              <th scope="row" className="w-2/5 px-3 py-1 font-serif font-semibold wrap-anywhere">
                <Link className={cn(tapLink, "justify-start scroll-mt-44 underline-offset-2 lg:scroll-mt-20")} to={`/works/${work.id}`}>
                  {work.title}
                </Link>
              </th>
              <td className="p-3">{labelOf(WORK_TYPES, work.type)}</td>
              <td className="p-3 tabular-nums">{work.original_year ?? ""}</td>
              <td className="p-3 wrap-anywhere">{work.creators.map((creator) => creator.name).join(", ")}</td>
              <td className="p-3 wrap-anywhere">{ownedLine(work, names) ?? ""}</td>
              <td className="p-3 tabular-nums">{work.owned_holding_count}</td>
              <td className="p-3 text-muted-foreground">{searching && matchedLine(work)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function LibraryResults({ items, names, view, searching }: {
  items: WorkSummary[];
  names: Map<string, string>;
  view: LibraryViewMode;
  searching: boolean;
}) {
  if (view === "table") return <WorkTable items={items} names={names} searching={searching} />;
  return (
    <ul aria-label="Works" className={layouts[view]}>
      {items.map((work) => <WorkCard key={work.id} work={work} names={names} view={view} searching={searching} />)}
    </ul>
  );
}

export function LibrarySkeleton({ view }: { view: LibraryViewMode }) {
  const rows = view === "list" || view === "table";
  return (
    <div role="status">
      <span className="sr-only">Loading…</span>
      <div aria-hidden className={cn(layouts[view === "table" ? "list" : view], "motion-safe:animate-pulse")}>
        {Array.from({ length: 6 }, (_, index) => (
          <div key={index} className={rows ? "flex items-center gap-3 rounded-xl border bg-card p-2.5" : "space-y-2"}>
            {view !== "table" && <div className={cn("aspect-2/3 rounded-lg bg-muted", rows ? "w-12 shrink-0" : "w-full")} />}
            <div className="w-full space-y-2">
              <div className="h-3 w-3/4 rounded-full bg-muted" />
              <div className="h-2.5 w-1/2 rounded-full bg-muted" />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
