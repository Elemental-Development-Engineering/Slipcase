import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useUrlParams } from "@/lib/url-params";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { LayoutGrid, Table2 } from "lucide-react";
import { m2 } from "@/lib/api/m2";
import { useAuth } from "@/features/auth/auth";
import type { ReferenceFormat, SearchParams, SearchSort, WorkSummary } from "@/lib/api/types";
import { ApiError } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { useReferenceData } from "@/lib/reference";
import { tapLink } from "@/lib/utils";
import { MATCHED_ON_LABELS, METADATA_STATES, OWNERSHIP_KINDS, WORK_TYPES, labelOf } from "@/lib/labels";

const PAGE_SIZE = 50;

/** URL parameters that map one-to-one onto `GET /search` (unknown query parameters are a 422 there). */
const FILTER_KEYS = [
  "type", "format", "owned_formats_only", "ownership_kind", "location_id", "digital_provider_id", "owned",
  "metadata_state", "creator", "series_id", "identifier", "year_from", "year_to", "missing",
  "activity_person_id", "activity_state",
] as const;
type FilterKey = (typeof FILTER_KEYS)[number];

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

const csv = (v: string | null | undefined): string[] => (v ? v.split(",").filter(Boolean) : []);

/**
 * Apply filter changes to the URL state, dropping combinations the server rejects as
 * `conflicting_filters` (contract 8.23) so a click can never produce a dead-end query.
 */
export function applyFilterChange(current: URLSearchParams, change: Partial<Record<FilterKey | "q" | "sort" | "view" | "offset", string | null>>): URLSearchParams {
  const next = new URLSearchParams(current);
  for (const [k, v] of Object.entries(change)) {
    if (v === null || v === undefined || v === "") next.delete(k);
    else next.set(k, v);
  }
  const has = (k: string) => next.has(k);
  const set = (k: string) => change[k as FilterKey] !== undefined && change[k as FilterKey] !== null && change[k as FilterKey] !== "";
  if (set("owned_formats_only")) next.delete("format");
  if (set("format")) next.delete("owned_formats_only");
  if (set("location_id")) {
    next.delete("digital_provider_id");
    if (has("ownership_kind") && !csv(next.get("ownership_kind")).includes("PHYSICAL")) next.delete("ownership_kind");
  }
  if (set("digital_provider_id")) {
    next.delete("location_id");
    if (next.get("ownership_kind") === "PHYSICAL") next.delete("ownership_kind");
  }
  if (set("ownership_kind")) {
    const kinds = csv(next.get("ownership_kind"));
    if (has("location_id") && !kinds.includes("PHYSICAL")) next.delete("location_id");
    if (has("digital_provider_id") && kinds.length === 1 && kinds[0] === "PHYSICAL") next.delete("digital_provider_id");
  }
  if (set("owned") && next.get("owned") === "false") {
    for (const k of ["ownership_kind", "location_id", "digital_provider_id", "owned_formats_only"]) next.delete(k);
  } else if (["ownership_kind", "location_id", "digital_provider_id", "owned_formats_only"].some(set) && next.get("owned") === "false") {
    next.delete("owned");
  }
  // A status is a person's current state (contract 12.5): it needs the person.
  if (!next.get("activity_person_id")) next.delete("activity_state");
  if (!("offset" in change)) next.delete("offset");
  return next;
}

function CheckGroup({ legend, options, selected, onChange }: { legend: string; options: ReferenceFormat[]; selected: string[]; onChange: (v: string[]) => void }) {
  return (
    <fieldset className="flex flex-col gap-1">
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      <div className="flex flex-wrap gap-x-4">
        {options.map((o) => (
          <label key={o.code} className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="size-5"
              checked={selected.includes(o.code)}
              onChange={(e) => onChange(e.target.checked ? [...selected, o.code] : selected.filter((c) => c !== o.code))}
            />
            {o.display_name}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function LabeledSelect({ label, value, onChange, children }: { label: string; value: string; onChange: (v: string) => void; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-sm">
      <span className="font-medium">{label}</span>
      <Select value={value} onChange={(e) => onChange(e.target.value)}>
        {children}
      </Select>
    </label>
  );
}

function ownedLine(work: WorkSummary, names: Map<string, string>): string | null {
  return work.owned_formats.length ? work.owned_formats.map((c) => names.get(c) ?? c).join(", ") : null;
}

function matchedLine(work: WorkSummary): string | null {
  return work.matched_on.length ? `Matched on ${work.matched_on.map((m) => MATCHED_ON_LABELS[m]).join(", ")}` : null;
}

export function WorkCard({ work, names }: { work: WorkSummary; names: Map<string, string> }) {
  const state = work.metadata_state === "VERIFIED" ? null : labelOf(METADATA_STATES, work.metadata_state);
  const formats = ownedLine(work, names);
  const matched = matchedLine(work);
  return (
    <li>
      <Link to={`/works/${work.id}`} className="flex min-h-11 flex-col gap-1 rounded-md border bg-card p-4 hover:bg-muted">
        <span className="font-serif text-lg leading-snug">{work.title}</span>
        <span className="text-sm text-muted-foreground">
          {labelOf(WORK_TYPES, work.type)}
          {work.original_year ? ` · ${work.original_year}` : ""}
          {state ? ` · ${state}` : ""}
        </span>
        {work.creators.length > 0 && <span className="text-sm text-muted-foreground">{work.creators.map((c) => c.name).join(", ")}</span>}
        <span className="text-sm">
          {work.owned_holding_count > 0 ? `Owned: ${work.owned_holding_count}` : "Not currently owned"}
          {formats && <span className="text-muted-foreground"> ({formats})</span>}
          <span className="text-muted-foreground">
            {" "}
            · {work.release_count} {work.release_count === 1 ? "release" : "releases"}
          </span>
        </span>
        {matched && <span className="text-xs text-muted-foreground">{matched}</span>}
      </Link>
    </li>
  );
}

function WorkTable({ items, names }: { items: WorkSummary[]; names: Map<string, string> }) {
  return (
    <div className="overflow-x-auto rounded-md border">
      <table className="w-full min-w-[40rem] text-left text-sm">
        <caption className="sr-only">Works</caption>
        <thead className="bg-muted">
          <tr>
            <th scope="col" className="p-2">Title</th>
            <th scope="col" className="p-2">Type</th>
            <th scope="col" className="p-2">Year</th>
            <th scope="col" className="p-2">Creators</th>
            <th scope="col" className="p-2">Owned formats</th>
            <th scope="col" className="p-2">Copies</th>
            <th scope="col" className="p-2">Matched on</th>
          </tr>
        </thead>
        <tbody>
          {items.map((w) => (
            <tr key={w.id} className="border-t">
              <th scope="row" className="p-2 font-normal">
                <Link className={tapLink} to={`/works/${w.id}`}>
                  {w.title}
                </Link>
              </th>
              <td className="p-2">{labelOf(WORK_TYPES, w.type)}</td>
              <td className="p-2">{w.original_year ?? ""}</td>
              <td className="p-2">{w.creators.map((c) => c.name).join(", ")}</td>
              <td className="p-2">{ownedLine(w, names) ?? ""}</td>
              <td className="p-2">{w.owned_holding_count}</td>
              <td className="p-2 text-muted-foreground">{w.matched_on.map((m) => MATCHED_ON_LABELS[m]).join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const SORTS: { value: SearchSort; label: string }[] = [
  { value: "title", label: "Title A to Z" },
  { value: "-title", label: "Title Z to A" },
  { value: "-year", label: "Newest first" },
  { value: "year", label: "Oldest first" },
  { value: "-created_at", label: "Recently added" },
  { value: "-updated_at", label: "Recently changed" },
];

/** Status filter options: the person's current state, worded for books and for films/series. */
const ACTIVITY_FILTERS: { value: string; label: string }[] = [
  { value: "READING,WATCHING", label: "Reading or watching now" },
  { value: "PAUSED", label: "Paused" },
  { value: "WANT_TO_READ,PLAN_TO_WATCH", label: "Want to read or plan to watch" },
  { value: "COMPLETED", label: "Read or watched" },
  { value: "DID_NOT_FINISH,STOPPED", label: "Did not finish or stopped" },
];

export function LibraryPage() {
  const { canWriteCatalog, me } = useAuth();
  // Only the profiles this user may view (GET /auth/me): an ungranted person is never offered.
  const profiles = me?.effective_scopes.includes("activity:read") ? me.profiles : [];
  const [params, setParams] = useUrlParams();
  const urlQ = params.get("q") ?? "";
  const [q, setQ] = useState(urlQ);
  const term = useDebounced(q.trim(), 250);
  const ref = useReferenceData();
  const series = useQuery({ queryKey: ["series-groups"], queryFn: () => m2.listSeriesGroups(), retry: false });
  const [creator, setCreator] = useState(params.get("creator") ?? "");
  const [identifier, setIdentifier] = useState(params.get("identifier") ?? "");
  const [yearFrom, setYearFrom] = useState(params.get("year_from") ?? "");
  const [yearTo, setYearTo] = useState(params.get("year_to") ?? "");
  const yearFromTerm = useDebounced(yearFrom, 350);
  const yearToTerm = useDebounced(yearTo, 350);
  const creatorTerm = useDebounced(creator.trim(), 350);
  const identifierTerm = useDebounced(identifier.trim(), 350);

  const update = (change: Parameters<typeof applyFilterChange>[1]) => setParams((cur) => applyFilterChange(cur, change), { replace: true });

  // Text inputs write to the URL after a short pause (keeps history clean while typing).
  useEffect(() => {
    if (term !== urlQ) update({ q: term });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [term]);
  useEffect(() => {
    if (creatorTerm !== (params.get("creator") ?? "")) update({ creator: creatorTerm });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [creatorTerm]);
  useEffect(() => {
    if (yearFromTerm !== (params.get("year_from") ?? "")) update({ year_from: yearFromTerm });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [yearFromTerm]);
  useEffect(() => {
    if (yearToTerm !== (params.get("year_to") ?? "")) update({ year_to: yearToTerm });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [yearToTerm]);
  useEffect(() => {
    if (identifierTerm !== (params.get("identifier") ?? "")) update({ identifier: identifierTerm });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identifierTerm]);

  const view = params.get("view") === "table" ? "table" : "grid";
  const offset = Math.max(0, Number(params.get("offset") ?? 0) || 0);
  const get = (k: FilterKey) => params.get(k) ?? "";
  const sortParam = (params.get("sort") ?? "") as SearchSort | "";

  const searchParams: SearchParams = { limit: PAGE_SIZE, offset };
  if (urlQ) searchParams.q = urlQ;
  for (const k of FILTER_KEYS) {
    const v = params.get(k);
    if (!v) continue;
    const yearKey = k === "year_from" || k === "year_to";
    if (yearKey && !/^\d{1,4}$/.test(v)) continue;
    (searchParams as Record<string, unknown>)[k] = yearKey ? Number(v) : v;
  }
  if (sortParam && (sortParam !== "relevance" || urlQ)) searchParams.sort = sortParam;

  const query = useQuery({
    queryKey: ["library", searchParams],
    placeholderData: keepPreviousData,
    queryFn: () => m2.searchWorks(searchParams),
    retry: false,
  });

  const data = query.data;
  const searching = urlQ !== "";
  const activeFilters = FILTER_KEYS.filter((k) => params.get(k)).length;
  const names = new Map((ref.data?.media_formats ?? []).map((f) => [f.code, f.display_name]));
  const formats = ref.data?.media_formats ?? [];
  const locations = ref.data?.locations ?? [];
  const providers = ref.data?.digital_providers ?? [];

  const clearAll = () => {
    setQ("");
    setCreator("");
    setIdentifier("");
    setYearFrom("");
    setYearTo("");
    setParams(() => new URLSearchParams(view === "table" ? { view: "table" } : {}), { replace: true });
  };

  const apiMessage = query.error instanceof ApiError ? query.error.message : (query.error as Error | null)?.message;

  return (
    <div className="flex flex-col gap-4">
      <h1 className="sr-only">Library</h1>
      <div className="flex flex-col gap-2 sm:flex-row">
        <Input
          type="search"
          role="searchbox"
          aria-label="Search the library"
          placeholder="Search titles, creators, series, codes"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          maxLength={200}
        />
        <div className="flex gap-1" role="group" aria-label="View">
          <Button type="button" variant={view === "grid" ? "default" : "outline"} aria-pressed={view === "grid"} onClick={() => update({ view: null })}>
            <LayoutGrid className="size-4" aria-hidden /> Grid
          </Button>
          <Button type="button" variant={view === "table" ? "default" : "outline"} aria-pressed={view === "table"} onClick={() => update({ view: "table" })}>
            <Table2 className="size-4" aria-hidden /> Table
          </Button>
        </div>
      </div>

      <details className="rounded-md border bg-card p-3" open={activeFilters > 0 || undefined}>
        <summary className="min-h-11 cursor-pointer text-sm font-medium leading-[2.75rem]">Filters{activeFilters > 0 ? ` (${activeFilters})` : ""}</summary>
        <div className="mt-2 flex flex-col gap-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <LabeledSelect label="Type" value={get("type")} onChange={(v) => update({ type: v })}>
              <option value="">All types</option>
              {WORK_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </LabeledSelect>
            <LabeledSelect label="Ownership" value={get("owned")} onChange={(v) => update({ owned: v })}>
              <option value="">Owned or not</option>
              <option value="true">Owned</option>
              <option value="false">Not owned</option>
            </LabeledSelect>
            <LabeledSelect label="Kind of copy" value={get("ownership_kind")} onChange={(v) => update({ ownership_kind: v })}>
              <option value="">Any kind</option>
              {OWNERSHIP_KINDS.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </LabeledSelect>
            <LabeledSelect label="Location" value={get("location_id")} onChange={(v) => update({ location_id: v })}>
              <option value="">Any location</option>
              {locations.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.path.join(" › ")}
                </option>
              ))}
            </LabeledSelect>
            <LabeledSelect label="Digital provider" value={get("digital_provider_id")} onChange={(v) => update({ digital_provider_id: v })}>
              <option value="">Any provider</option>
              {providers.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.label}
                </option>
              ))}
            </LabeledSelect>
            <LabeledSelect label="How well known" value={get("metadata_state")} onChange={(v) => update({ metadata_state: v })}>
              <option value="">Any</option>
              {METADATA_STATES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </LabeledSelect>
            <LabeledSelect label="Series" value={get("series_id")} onChange={(v) => update({ series_id: v })}>
              <option value="">Any series</option>
              {series.data?.items.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
              {get("series_id") && !series.data?.items.some((s) => s.id === get("series_id")) && <option value={get("series_id")}>Selected series</option>}
            </LabeledSelect>
            {profiles.length > 0 && (
              <LabeledSelect label="Activity of" value={get("activity_person_id")} onChange={(v) => update({ activity_person_id: v })}>
                <option value="">Anyone or no one</option>
                {profiles.map((p) => (
                  <option key={p.person_id} value={p.person_id}>
                    {p.display_name}
                  </option>
                ))}
              </LabeledSelect>
            )}
            {profiles.length > 0 && get("activity_person_id") && (
              <LabeledSelect label="Their status" value={get("activity_state")} onChange={(v) => update({ activity_state: v })}>
                <option value="">Any (logged at all)</option>
                {ACTIVITY_FILTERS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </LabeledSelect>
            )}
            <label className="flex flex-col gap-1 text-sm">
              <span className="font-medium">Creator</span>
              <Input value={creator} onChange={(e) => setCreator(e.target.value)} maxLength={200} />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="font-medium">Identifier (barcode, ISBN, ID)</span>
              <Input value={identifier} onChange={(e) => setIdentifier(e.target.value)} maxLength={64} />
            </label>
          </div>
          {formats.length > 0 && (
            <>
              <CheckGroup legend="Has an edition in format" options={formats} selected={csv(get("format"))} onChange={(v) => update({ format: v.join(",") })} />
              <CheckGroup legend="Owned only in format" options={formats} selected={csv(get("owned_formats_only"))} onChange={(v) => update({ owned_formats_only: v.join(",") })} />
            </>
          )}
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="font-medium">Year from</span>
              <Input className="w-28" inputMode="numeric" maxLength={4} value={yearFrom} onChange={(e) => setYearFrom(e.target.value.replace(/\D/g, ""))} />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="font-medium">Year to</span>
              <Input className="w-28" inputMode="numeric" maxLength={4} value={yearTo} onChange={(e) => setYearTo(e.target.value.replace(/\D/g, ""))} />
            </label>
          </div>
          <CheckGroup
            legend="Missing"
            options={[{ code: "identifiers", display_name: "Identifiers" }, { code: "formats", display_name: "Formats" }] as ReferenceFormat[]}
            selected={csv(get("missing"))}
            onChange={(v) => update({ missing: v.join(",") })}
          />
          <div className="flex flex-wrap items-end gap-3">
            <LabeledSelect label="Sort by" value={sortParam} onChange={(v) => update({ sort: v })}>
              <option value="">{searching ? "Best match" : "Title A to Z"}</option>
              {SORTS.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </LabeledSelect>
            <Button type="button" variant="outline" onClick={clearAll}>
              Clear filters
            </Button>
          </div>
        </div>
      </details>

      {query.isError && <Alert variant="danger">Could not load the library. {apiMessage}</Alert>}

      {data && data.items.length === 0 && (
        <p className="py-8 text-center text-muted-foreground">
          {searching || activeFilters > 0 ? (
            <>No matches{searching ? <> for “{urlQ}”</> : null}.</>
          ) : (
            <>
              Nothing in the library yet.
              {canWriteCatalog ? (
                <>
                  {" "}
                  <Link className={tapLink} to="/add">Add your first title</Link>.
                </>
              ) : null}
            </>
          )}
        </p>
      )}

      {data && data.items.length > 0 && (
        <>
          <p className="text-sm text-muted-foreground" aria-live="polite">
            {data.total} {data.total === 1 ? "work" : "works"}
            {searching ? ` matching “${urlQ}”` : ""}
          </p>
          {view === "table" ? (
            <WorkTable items={data.items} names={names} />
          ) : (
            <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {data.items.map((w) => (
                <WorkCard key={w.id} work={w} names={names} />
              ))}
            </ul>
          )}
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
      {query.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
    </div>
  );
}
