import { useEffect, useReducer, useRef, useState } from "react";
import { Link } from "react-router";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Grid2X2, Grid3X3, List, SlidersHorizontal, Table2 } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ActiveFilterPill, FilterChip } from "@/components/ui/chip";
import { Input } from "@/components/ui/input";
import { Sheet } from "@/components/ui/sheet";
import { primaryProfileId } from "@/features/activity/profiles";
import { useAuth } from "@/features/auth/auth";
import { ApiError } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import { queryKeys } from "@/lib/api/query-keys";
import type { SearchParams, SearchSort } from "@/lib/api/types";
import { LIBRARY_VIEW_MODES, useDisplay, type LibraryViewMode } from "@/lib/display";
import { useReferenceData } from "@/lib/reference";
import { useUrlParams } from "@/lib/url-params";
import { cn, tapLink } from "@/lib/utils";
import {
  FILTER_KEYS,
  LibraryFilterFields,
  applyFilterChange,
  defaultSort,
  filterPillLabel,
  libraryFilterOptions,
  quickFilters,
  type FilterChange,
  type FilterKey,
} from "./LibraryFilters";
import { LibraryResults, LibrarySkeleton } from "./LibraryResults";

export { applyFilterChange } from "./LibraryFilters";
export { WorkCard } from "./LibraryResults";

const PAGE_SIZE = 50;
const VIEWS = {
  cozy: { label: "Cozy", Icon: Grid2X2 },
  compact: { label: "Compact", Icon: Grid3X3 },
  list: { label: "List", Icon: List },
  table: { label: "Table", Icon: Table2 },
} satisfies Record<LibraryViewMode, { label: string; Icon: typeof List }>;

type FilterSheetState = { kind: "closed" } | { kind: "open" };
type FilterSheetAction = { type: "open" } | { type: "close" };

function filterSheetReducer(state: FilterSheetState, action: FilterSheetAction): FilterSheetState {
  switch (state.kind) {
    case "closed": return action.type === "open" ? { kind: "open" } : state;
    case "open": return action.type === "close" ? { kind: "closed" } : state;
  }
}

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}

export function LibraryPage() {
  const { canWriteCatalog, me } = useAuth();
  const profiles = me?.effective_scopes.includes("activity:read") ? me.profiles : [];
  const primary = primaryProfileId(profiles, me?.user?.person_id);
  const { preferences, dispatch } = useDisplay();
  const [sheet, dispatchSheet] = useReducer(filterSheetReducer, { kind: "closed" });
  const filterTrigger = useRef<HTMLButtonElement>(null);
  const closeSheet = () => dispatchSheet({ type: "close" });
  const [params, setParams] = useUrlParams();

  const urlQ = params.get("q") ?? "";
  const term = useDebounced(urlQ.trim(), 250);
  const ref = useReferenceData();
  const series = useQuery({ queryKey: queryKeys.series, queryFn: () => m2.listSeriesGroups(), retry: false });
  const textFilters = {
    creator: useDebounced((params.get("creator") ?? "").trim(), 350),
    identifier: useDebounced((params.get("identifier") ?? "").trim(), 350),
    year_from: useDebounced(params.get("year_from") ?? "", 350),
    year_to: useDebounced(params.get("year_to") ?? "", 350),
  };

  const update = (change: FilterChange) => setParams((current) => applyFilterChange(current, change), { replace: true });
  const viewParam = params.get("view");
  const view = viewParam === "grid" ? "cozy" : LIBRARY_VIEW_MODES.find((mode) => mode === viewParam) ?? preferences.libraryView;
  function changeView(mode: LibraryViewMode) {
    dispatch({ type: "set_library_view", libraryView: mode });
    setParams((current) => {
      current.set("view", mode);
      return current;
    }, { replace: true });
  }

  const offset = Math.max(0, Number(params.get("offset") ?? 0) || 0);
  const sortParam = (params.get("sort") ?? "") as SearchSort | "";
  const searchParams: SearchParams = { limit: PAGE_SIZE, offset };
  if (term) searchParams.q = term;
  for (const key of FILTER_KEYS) {
    const value = key === "creator" || key === "identifier" || key === "year_from" || key === "year_to" ? textFilters[key] : params.get(key);
    if (!value) continue;
    const yearKey = key === "year_from" || key === "year_to";
    if (yearKey && !/^\d{1,4}$/.test(value)) continue;
    (searchParams as Record<string, unknown>)[key] = yearKey ? Number(value) : value;
  }
  if (sortParam && (sortParam !== "relevance" || term)) searchParams.sort = sortParam;

  const query = useQuery({
    queryKey: queryKeys.library.search(searchParams),
    placeholderData: keepPreviousData,
    queryFn: () => m2.searchWorks(searchParams),
    retry: false,
  });

  const data = query.data;
  const searching = urlQ !== "";
  const { chips, quickKeys } = quickFilters(params, primary);
  const options = libraryFilterOptions(ref.data, series.data?.items ?? [], profiles);
  const names = new Map(options.format.map(({ value, label }) => [value, label]));
  const activeFacets = FILTER_KEYS.filter((key) => params.get(key));
  const activeKeys: (FilterKey | "sort")[] = [...activeFacets];
  if (sortParam && sortParam !== defaultSort(params) && (sortParam !== "relevance" || urlQ.trim())) activeKeys.push("sort");
  const deepKeys = activeKeys.filter((key) => !quickKeys.has(key));
  const hasFilters = searching || activeKeys.length > 0 || sortParam !== "";
  const clearAll = () => update({ ...Object.fromEntries(FILTER_KEYS.map((key) => [key, null])), q: null, sort: null });
  const apiMessage = query.error instanceof ApiError ? query.error.message : query.error?.message;
  const count = data && `${data.total} ${data.total === 1 ? "work" : "works"}`;

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <h1 className="sr-only">Library</h1>
      <div className="sticky top-[calc(3.25rem+1px)] z-10 -mx-1 grid gap-2 rounded-b-xl border-b bg-background px-1 pt-1 pb-2 md:top-0 lg:flex lg:items-center">
        <div className="flex min-w-0 items-center gap-2 lg:flex-1">
          <Input
            type="search"
            role="searchbox"
            aria-label="Search the library"
            placeholder="Search titles, creators, series, codes"
            value={urlQ}
            onChange={(event) => update({ q: event.target.value })}
            maxLength={200}
          />
          <Button asChild variant="outline" className="min-h-11 shrink-0 gap-1.5 px-2.5 sm:px-3">
            <button
              ref={filterTrigger}
              type="button"
              aria-haspopup="dialog"
              aria-expanded={sheet.kind === "open"}
              onClick={() => dispatchSheet({ type: "open" })}
            >
              <SlidersHorizontal className="size-4" aria-hidden />
              <span aria-hidden={activeKeys.length > 0 || undefined}>Filters</span>
              {activeKeys.length > 0 && (
                <>
                  <span className="sr-only">Filters, {activeKeys.length} active</span>
                  <span aria-hidden className="rounded-full bg-accent-soft px-1.5 text-xs leading-5 text-accent tabular-nums">
                    {activeKeys.length}
                  </span>
                </>
              )}
            </button>
          </Button>
        </div>
        <div className="grid grid-cols-4 gap-0.5 rounded-xl border bg-muted p-0.5 lg:shrink-0" role="group" aria-label="View">
          {LIBRARY_VIEW_MODES.map((mode) => {
            const { label, Icon } = VIEWS[mode];
            return (
              <Button
                key={mode}
                type="button"
                variant="ghost"
                aria-pressed={view === mode}
                className={cn("gap-1.5 rounded-lg px-1 text-xs sm:px-2.5 sm:text-sm", view === mode && "bg-card text-accent shadow-xs hover:bg-card")}
                onClick={() => changeView(mode)}
              >
                <Icon className="hidden size-4 sm:block" aria-hidden />
                {label}
              </Button>
            );
          })}
        </div>
      </div>

      <div className="no-scrollbar flex gap-1.5 overflow-x-auto overscroll-x-contain py-0.5" role="group" aria-label="Quick filters">
        {chips.map(({ label, active, change }) => (
          <FilterChip key={label} active={active} className="shrink-0 whitespace-nowrap focus-visible:outline-offset-[-3px]" onClick={() => update(change)}>
            {label}
          </FilterChip>
        ))}
      </div>

      <div className="flex min-w-0 flex-col gap-1">
        <div className="flex items-center justify-between gap-2">
          <p className="min-w-0 text-sm wrap-anywhere text-muted-foreground" aria-live="polite">
            {count}{count && searching ? ` matching “${urlQ}”` : ""}
          </p>
          {hasFilters && <Button type="button" variant="ghost" className="shrink-0 px-2 text-accent" onClick={clearAll}>Clear all</Button>}
        </div>
        {deepKeys.length > 0 && (
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Active filters">
            {deepKeys.map((key) => (
              <ActiveFilterPill key={key} label={filterPillLabel(key, params.get(key) ?? "", options)} onRemove={() => update({ [key]: null })} />
            ))}
          </div>
        )}
      </div>

      <Sheet
        open={sheet.kind === "open"}
        onClose={closeSheet}
        fallbackFocus={filterTrigger}
        title="Filter and sort"
        footer={(
          <div className="grid grid-cols-2 gap-2">
            <Button type="button" variant="outline" className="px-2" onClick={clearAll}>Clear filters</Button>
            <Button type="button" className="px-2" onClick={closeSheet}>
              {count && !query.isFetching ? `Show ${count}` : "Done"}
            </Button>
          </div>
        )}
      >
        <LibraryFilterFields params={params} options={options} update={update} />
      </Sheet>

      {query.isError && <Alert variant="danger">Could not load the library. {apiMessage}</Alert>}
      {query.isPending && <LibrarySkeleton view={view} />}

      {data && data.items.length === 0 && (
        <p className="py-8 text-center wrap-anywhere text-muted-foreground">
          {searching || activeFacets.length > 0 ? (
            <>No matches{searching ? <> for “{urlQ}”</> : null}.</>
          ) : (
            <>
              Nothing in the library yet.
              {canWriteCatalog && <> <Link className={tapLink} to="/add">Add your first title</Link>.</>}
            </>
          )}
        </p>
      )}

      {data && data.items.length > 0 && (
        <>
          <LibraryResults items={data.items} names={names} view={view} searching={searching} />
          {data.total > PAGE_SIZE && (
            <nav aria-label="Pagination" className="flex items-center justify-between gap-2">
              <Button variant="outline" disabled={offset === 0} onClick={() => update({ offset: String(Math.max(0, offset - PAGE_SIZE)) })}>
                Previous
              </Button>
              <span className="text-sm text-muted-foreground">
                {offset + 1}–{Math.min(offset + PAGE_SIZE, data.total)} of {data.total}
              </span>
              <Button variant="outline" disabled={offset + PAGE_SIZE >= data.total} onClick={() => update({ offset: String(offset + PAGE_SIZE) })}>
                Next
              </Button>
            </nav>
          )}
        </>
      )}
    </div>
  );
}
