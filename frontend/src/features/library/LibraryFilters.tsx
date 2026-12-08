import type { ReactNode } from "react";
import { Input, Select } from "@/components/ui/input";
import type { ProfileAccess } from "@/lib/api/activity";
import type { ReferenceData, SearchSort, SeriesGroupView } from "@/lib/api/types";
import { METADATA_STATES, OWNERSHIP_KINDS, WORK_TYPES, labelOf } from "@/lib/labels";

/** Facet keys shared by the Library URL and GET /search. */
export const FILTER_KEYS = [
  "type", "format", "owned_formats_only", "ownership_kind", "location_id", "digital_provider_id", "owned",
  "metadata_state", "creator", "series_id", "identifier", "year_from", "year_to", "missing",
  "activity_person_id", "activity_state",
] as const;
export type FilterKey = (typeof FILTER_KEYS)[number];

export type FilterChange = Partial<Record<FilterKey | "q" | "sort" | "view" | "offset", string | null>>;

const csv = (v: string | null | undefined): string[] => (v ? v.split(",").filter(Boolean) : []);

/**
 * Apply filter changes to the URL state, dropping combinations the server rejects as
 * `conflicting_filters` (contract 8.23) so a click can never produce a dead-end query.
 */
export function applyFilterChange(current: URLSearchParams, change: FilterChange): URLSearchParams {
  const next = new URLSearchParams(current);
  for (const [k, v] of Object.entries(change)) {
    if (v === null || v === undefined || v === "") next.delete(k);
    else next.set(k, v);
  }
  const has = (k: string) => next.has(k);
  const set = (k: FilterKey) => !!change[k];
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
  } else if ((["ownership_kind", "location_id", "digital_provider_id", "owned_formats_only"] as const).some(set) && next.get("owned") === "false") {
    next.delete("owned");
  }
  // A status is a person's current state (contract 12.5): it needs the person.
  if (!next.get("activity_person_id")) next.delete("activity_state");
  if (!("offset" in change)) next.delete("offset");
  return next;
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

const IN_PROGRESS = "READING,WATCHING";
const NEEDS_CHECK = "NEEDS_VERIFICATION";

export function quickFilters(params: URLSearchParams, primary: string | null) {
  const inProgress = csv(params.get("activity_state")).sort().join(",") === IN_PROGRESS
    && primary !== null && params.get("activity_person_id") === primary;
  const facets: { label: string; active: boolean; change: FilterChange }[] = [
    { label: "Books", active: params.get("type") === "BOOK", change: { type: "BOOK" } },
    { label: "Films", active: params.get("type") === "FILM", change: { type: "FILM" } },
    { label: "TV", active: params.get("type") === "TV_SERIES", change: { type: "TV_SERIES" } },
    { label: "Owned", active: params.get("owned") === "true", change: { owned: "true" } },
    { label: "Not owned", active: params.get("owned") === "false", change: { owned: "false" } },
  ];
  if (primary !== null) {
    facets.push({ label: "In progress", active: inProgress, change: { activity_person_id: primary, activity_state: IN_PROGRESS } });
  }
  facets.push({ label: "Needs check", active: params.get("metadata_state") === NEEDS_CHECK, change: { metadata_state: NEEDS_CHECK } });

  const quickKeys = new Set(facets.filter((facet) => facet.active).flatMap((facet) => Object.keys(facet.change)));
  return {
    quickKeys,
    chips: [
      {
        label: "All",
        active: quickKeys.size === 0,
        change: { type: null, owned: null, metadata_state: null, ...(inProgress && { activity_person_id: null, activity_state: null }) },
      },
      ...facets.map((facet) => ({
        ...facet,
        change: facet.active ? Object.fromEntries(Object.keys(facet.change).map((key) => [key, null])) : facet.change,
      })),
    ],
  };
}

type Option = { value: string; label: string };
const OWNERSHIP = [{ value: "true", label: "Owned" }, { value: "false", label: "Not owned" }];
const MISSING = [{ value: "identifiers", label: "Identifiers" }, { value: "formats", label: "Formats" }];
const RELEVANCE: Option = { value: "relevance", label: "Best match" };

const FILTER_LABELS = {
  type: "Type",
  metadata_state: "How well known",
  series_id: "Series",
  creator: "Creator",
  identifier: "Identifier",
  owned: "Ownership",
  ownership_kind: "Kind of copy",
  location_id: "Location",
  digital_provider_id: "Digital provider",
  format: "Has an edition in format",
  owned_formats_only: "Owned only in format",
  activity_person_id: "Activity of",
  activity_state: "Their status",
  year_from: "Year from",
  year_to: "Year to",
  missing: "Missing",
  sort: "Sort by",
} satisfies Record<FilterKey | "sort", string>;

export function libraryFilterOptions(reference: ReferenceData | undefined, series: SeriesGroupView[], profiles: ProfileAccess[]) {
  const formats = reference?.media_formats.map((format) => ({ value: format.code, label: format.display_name })) ?? [];
  return {
    type: WORK_TYPES,
    metadata_state: METADATA_STATES,
    series_id: series.map((group) => ({ value: group.id, label: group.name })),
    owned: OWNERSHIP,
    ownership_kind: OWNERSHIP_KINDS,
    location_id: reference?.locations.map((location) => ({ value: location.id, label: location.path.join(" › ") })) ?? [],
    digital_provider_id: reference?.digital_providers.map((provider) => ({ value: provider.id, label: provider.label })) ?? [],
    format: formats,
    owned_formats_only: formats,
    activity_person_id: profiles.map((profile) => ({ value: profile.person_id, label: profile.display_name })),
    activity_state: ACTIVITY_FILTERS,
    missing: MISSING,
    sort: [RELEVANCE, ...SORTS],
  } satisfies Partial<Record<FilterKey | "sort", Option[]>>;
}

type FilterOptions = ReturnType<typeof libraryFilterOptions>;
type ChoiceKey = keyof FilterOptions;

export function defaultSort(params: URLSearchParams): SearchSort | "" {
  if (params.get("q")?.trim()) return "relevance";
  return params.get("series_id") ? "" : "title";
}

function choiceLabel(key: ChoiceKey, value: string, options: FilterOptions): string {
  const exact = options[key].find((option) => option.value === value);
  if (exact) return exact.label;
  switch (key) {
    case "series_id": return "Selected series";
    case "location_id": return "Selected location";
    case "digital_provider_id": return "Selected provider";
    case "activity_person_id": return "Selected profile";
    default: return csv(value).map((part) => labelOf(options[key], part)).join(", ");
  }
}

export function filterPillLabel(key: FilterKey | "sort", value: string, options: FilterOptions) {
  const label = key === "sort" ? "Sort" : FILTER_LABELS[key];
  const detail = key in options ? choiceLabel(key as ChoiceKey, value, options) : value;
  return `${label}: ${detail}`;
}

function CheckGroup({ legend, options, selected, onChange }: {
  legend: string;
  options: Option[];
  selected: string[];
  onChange: (values: string[]) => void;
}) {
  return (
    <fieldset className="min-w-0">
      <legend className="mb-2 text-sm font-medium">{legend}</legend>
      <div className="flex flex-wrap gap-1.5">
        {options.map(({ value, label }) => (
          <label key={value} className="inline-flex min-h-11 min-w-11 max-w-full cursor-pointer items-center gap-2 rounded-full border border-border-strong bg-card px-3 py-1 text-sm wrap-anywhere has-checked:border-accent has-checked:bg-accent-soft has-checked:text-accent hover:bg-muted">
            <input
              type="checkbox"
              className="size-4 shrink-0 accent-accent"
              checked={selected.includes(value)}
              onChange={(event) => onChange(event.target.checked ? [...selected, value] : selected.filter((code) => code !== value))}
            />
            {label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function FilterSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid gap-3 border-t pt-4">
      <h3 className="font-serif text-lg font-semibold">{title}</h3>
      {children}
    </section>
  );
}

export function LibraryFilterFields({ params, options, update }: {
  params: URLSearchParams;
  options: FilterOptions;
  update: (change: FilterChange) => void;
}) {
  const get = (key: FilterKey | "sort") => params.get(key) ?? "";
  const searching = !!params.get("q")?.trim();
  const selectField = (key: ChoiceKey, emptyLabel: string) => {
    const isSort = key === "sort";
    const selected = get(key);
    const choices = isSort && !searching ? SORTS : options[key];
    const value = isSort ? (selected === "relevance" && !searching ? defaultSort(params) : selected || defaultSort(params)) : selected;
    return (
      <label className="grid min-w-0 gap-1 text-sm">
        <span className="font-medium">{FILTER_LABELS[key]}</span>
        <Select value={value} onChange={(event) => update({ [key]: event.target.value })}>
          {(!isSort || (!searching && get("series_id"))) && <option value="">{emptyLabel}</option>}
          {choices.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
          {value && !choices.some((choice) => choice.value === value) && <option value={value}>{choiceLabel(key, value, options)}</option>}
        </Select>
      </label>
    );
  };

  const textField = (key: "creator" | "identifier" | "year_from" | "year_to", maxLength: number) => {
    const year = key === "year_from" || key === "year_to";
    return (
      <label className="grid min-w-0 gap-1 text-sm">
        <span className="font-medium">{key === "identifier" ? "Identifier (barcode, ISBN, ID)" : FILTER_LABELS[key]}</span>
        <Input
          inputMode={year ? "numeric" : undefined}
          maxLength={maxLength}
          value={get(key)}
          onChange={(event) => update({ [key]: year ? event.target.value.replace(/\D/g, "") : event.target.value })}
        />
      </label>
    );
  };

  const checks = (key: "format" | "owned_formats_only" | "missing") => (
    <CheckGroup legend={FILTER_LABELS[key]} options={options[key]} selected={csv(get(key))} onChange={(values) => update({ [key]: values.join(",") })} />
  );

  return (
    <div className="grid gap-5">
      {selectField("sort", "Series order")}
      <FilterSection title="Media & Catalog">
        <div className="grid gap-3 min-[360px]:grid-cols-2">
          {selectField("type", "All types")}
          {selectField("metadata_state", "Any")}
        </div>
        {selectField("series_id", "Any series")}
        {textField("creator", 200)}
        {textField("identifier", 64)}
      </FilterSection>
      <FilterSection title="Ownership & Place">
        <div className="grid gap-3 min-[360px]:grid-cols-2">
          {selectField("owned", "Owned or not")}
          {selectField("ownership_kind", "Any kind")}
        </div>
        {selectField("location_id", "Any location")}
        {selectField("digital_provider_id", "Any provider")}
      </FilterSection>
      {options.format.length > 0 && (
        <FilterSection title="Formats">
          {checks("format")}
          {checks("owned_formats_only")}
        </FilterSection>
      )}
      {options.activity_person_id.length > 0 && (
        <FilterSection title="Activity">
          {selectField("activity_person_id", "Anyone or no one")}
          {get("activity_person_id") && selectField("activity_state", "Any (logged at all)")}
        </FilterSection>
      )}
      <FilterSection title="Year & Completeness">
        <div className="grid grid-cols-2 gap-3">
          {textField("year_from", 4)}
          {textField("year_to", 4)}
        </div>
        {checks("missing")}
      </FilterSection>
    </div>
  );
}
