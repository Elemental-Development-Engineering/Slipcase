import { queryKeys } from "@/lib/api/query-keys";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { m2 } from "@/lib/api/m2";
import type {
  ContentRole,
  CoverageStatus,
  CreatorInput,
  CreatorRole,
  CreatorView,
  ReferenceFormat,
  ReleaseContentInput,
  ReleaseContentView,
  ReleaseFormatInput,
  ReleaseFormatView,
  SeasonCoverageInput,
  SeasonCoverageView,
  SeriesKind,
  SeriesMembershipInput,
  SeriesMembershipView,
  WorkRef,
  WorkType,
} from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { CONTENT_ROLES, COVERAGE_STATUSES, CREATOR_ROLES, SERIES_KINDS, WORK_TYPES, labelOf } from "@/lib/labels";

/* ------------------------------ shared bits ------------------------------ */

/** Errors under a dotted prefix ("contents.0.season_coverage"), shown as one list. */
export function ErrorList({ errors, prefix }: { errors: Record<string, string>; prefix: string }) {
  const msgs = Object.entries(errors)
    .filter(([k]) => k === prefix || k.startsWith(`${prefix}.`))
    .map(([, v]) => v);
  if (msgs.length === 0) return null;
  return (
    <ul className="list-inside list-disc text-sm text-danger" role="alert">
      {[...new Set(msgs)].map((m) => (
        <li key={m}>{m}</li>
      ))}
    </ul>
  );
}

function move<T>(rows: T[], i: number, d: -1 | 1): T[] {
  const j = i + d;
  if (j < 0 || j >= rows.length) return rows;
  const next = [...rows];
  [next[i], next[j]] = [next[j]!, next[i]!];
  return next;
}

function RowControls({ i, n, label, onMove, onRemove, canRemove = true }: { i: number; n: number; label: string; onMove: (d: -1 | 1) => void; onRemove: () => void; canRemove?: boolean }) {
  return (
    <div className="flex gap-1">
      <Button type="button" variant="ghost" size="sm" aria-label={`Move ${label} up`} disabled={i === 0} onClick={() => onMove(-1)}>
        <ArrowUp className="size-4" aria-hidden />
      </Button>
      <Button type="button" variant="ghost" size="sm" aria-label={`Move ${label} down`} disabled={i === n - 1} onClick={() => onMove(1)}>
        <ArrowDown className="size-4" aria-hidden />
      </Button>
      <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${label}`} disabled={!canRemove} onClick={onRemove}>
        <Trash2 className="size-4" aria-hidden />
      </Button>
    </div>
  );
}

const text = (s: string): string | null => (s.trim() === "" ? null : s.trim());

/* -------------------------------- creators -------------------------------- */

export interface CreatorRow {
  name: string;
  role: CreatorRole;
  role_detail: string;
}
export const creatorRowsFrom = (v: CreatorView[]): CreatorRow[] => v.map((c) => ({ name: c.name, role: c.role, role_detail: c.role_detail ?? "" }));
export const creatorsToInput = (rows: CreatorRow[]): CreatorInput[] =>
  rows.filter((r) => r.name.trim() !== "").map((r) => ({ name: r.name.trim(), role: r.role, role_detail: text(r.role_detail) }));

export function CreatorsEditor({ rows, onChange, defaultRole = "AUTHOR" }: { rows: CreatorRow[]; onChange: (r: CreatorRow[]) => void; defaultRole?: CreatorRole }) {
  const set = (i: number, p: Partial<CreatorRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  return (
    <div className="flex flex-col gap-2">
      {rows.map((r, i) => (
        <div key={i} className="grid grid-cols-[1fr_auto] items-start gap-2 sm:grid-cols-[2fr_1fr_1fr_auto]">
          <Input aria-label={`Creator ${i + 1} name`} placeholder="Name" value={r.name} onChange={(e) => set(i, { name: e.target.value })} />
          <RowControls i={i} n={rows.length} label={`creator ${i + 1}`} onMove={(d) => onChange(move(rows, i, d))} onRemove={() => onChange(rows.filter((_, j) => j !== i))} />
          <Select aria-label={`Creator ${i + 1} role`} value={r.role} onChange={(e) => set(i, { role: e.target.value as CreatorRole })}>
            {CREATOR_ROLES.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Input aria-label={`Creator ${i + 1} role detail`} placeholder="Detail (optional)" value={r.role_detail} onChange={(e) => set(i, { role_detail: e.target.value })} />
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => onChange([...rows, { name: "", role: defaultRole, role_detail: "" }])}>
        <Plus className="size-4" aria-hidden /> Add creator
      </Button>
    </div>
  );
}

/* --------------------------------- series --------------------------------- */

export interface SeriesRow {
  name: string;
  kind: SeriesKind;
  label: string;
  sort_index: string;
}
export const seriesRowsFrom = (v: SeriesMembershipView[]): SeriesRow[] =>
  v.map((s) => ({ name: s.name, kind: s.kind, label: s.label ?? "", sort_index: s.sort_index == null ? "" : String(s.sort_index) }));
export const seriesToInput = (rows: SeriesRow[]): SeriesMembershipInput[] =>
  rows
    .filter((r) => r.name.trim() !== "")
    .map((r) => {
      const idx = r.sort_index.trim() === "" ? NaN : Number(r.sort_index);
      return { name: r.name.trim(), kind: r.kind, label: text(r.label), sort_index: Number.isFinite(idx) ? idx : null };
    });

export function SeriesEditor({ rows, onChange }: { rows: SeriesRow[]; onChange: (r: SeriesRow[]) => void }) {
  const set = (i: number, p: Partial<SeriesRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  return (
    <div className="flex flex-col gap-2">
      {rows.map((r, i) => (
        <div key={i} className="grid grid-cols-[1fr_auto] items-start gap-2 sm:grid-cols-[2fr_1fr_1fr_6rem_auto]">
          <Input aria-label={`Series ${i + 1} name`} placeholder="Series name" value={r.name} onChange={(e) => set(i, { name: e.target.value })} />
          <Button type="button" variant="ghost" size="sm" aria-label={`Remove series ${i + 1}`} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
            <Trash2 className="size-4" aria-hidden />
          </Button>
          <Select aria-label={`Series ${i + 1} kind`} value={r.kind} onChange={(e) => set(i, { kind: e.target.value as SeriesKind })}>
            {SERIES_KINDS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Input aria-label={`Series ${i + 1} label`} placeholder="Label (Book 1)" value={r.label} onChange={(e) => set(i, { label: e.target.value })} />
          <Input aria-label={`Series ${i + 1} position`} placeholder="Order" inputMode="decimal" value={r.sort_index} onChange={(e) => set(i, { sort_index: e.target.value })} />
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => onChange([...rows, { name: "", kind: "BOOK_SERIES", label: "", sort_index: "" }])}>
        <Plus className="size-4" aria-hidden /> Add series
      </Button>
    </div>
  );
}

/* --------------------------------- formats --------------------------------- */

export interface FormatRow {
  code: string;
  quantity: string;
  description: string;
  technical_notes: string;
}
export const formatRowsFrom = (v: ReleaseFormatView[]): FormatRow[] =>
  v.map((f) => ({ code: f.code, quantity: f.quantity == null ? "" : String(f.quantity), description: f.description ?? "", technical_notes: f.technical_notes ?? "" }));
export const formatsToInput = (rows: FormatRow[]): ReleaseFormatInput[] =>
  rows
    .filter((r) => r.code !== "")
    .map((r) => {
      const q = r.quantity.trim() === "" ? null : Number(r.quantity);
      return { code: r.code, quantity: q !== null && Number.isInteger(q) ? q : null, description: text(r.description), technical_notes: text(r.technical_notes) };
    });

export function FormatsEditor({ rows, onChange, formats }: { rows: FormatRow[]; onChange: (r: FormatRow[]) => void; formats: ReferenceFormat[] }) {
  const set = (i: number, p: Partial<FormatRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  const used = new Set(rows.map((r) => r.code));
  const unused = formats.filter((f) => !used.has(f.code));
  return (
    <div className="flex flex-col gap-3">
      {rows.length === 0 && <p className="text-sm text-muted-foreground">Format not verified. Add the formats this edition comes in.</p>}
      {rows.map((r, i) => (
        <div key={i} className="grid grid-cols-[1fr_auto] items-start gap-2 rounded-md border p-2 sm:grid-cols-[2fr_7rem_auto]">
          <Select aria-label={`Format ${i + 1}`} value={r.code} onChange={(e) => set(i, { code: e.target.value })}>
            {formats
              .filter((f) => f.code === r.code || !used.has(f.code))
              .map((f) => (
                <option key={f.code} value={f.code}>
                  {f.display_name}
                </option>
              ))}
          </Select>
          <RowControls i={i} n={rows.length} label={`format ${i + 1}`} onMove={(d) => onChange(move(rows, i, d))} onRemove={() => onChange(rows.filter((_, j) => j !== i))} />
          <Input
            aria-label={`Format ${i + 1} quantity`}
            placeholder="Qty"
            inputMode="numeric"
            title="Number of discs or volumes. Leave empty if unknown."
            value={r.quantity}
            onChange={(e) => set(i, { quantity: e.target.value })}
          />
          <Input aria-label={`Format ${i + 1} description`} placeholder="Description (optional)" value={r.description} onChange={(e) => set(i, { description: e.target.value })} />
          <Input aria-label={`Format ${i + 1} technical notes`} placeholder="Technical notes (region, edition)" value={r.technical_notes} onChange={(e) => set(i, { technical_notes: e.target.value })} />
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" disabled={unused.length === 0} onClick={() => onChange([...rows, { code: unused[0]!.code, quantity: "", description: "", technical_notes: "" }])}>
        <Plus className="size-4" aria-hidden /> Add format
      </Button>
    </div>
  );
}

/* ---------------------------- TV season coverage ---------------------------- */

export interface CoverageRow {
  season_number: string;
  coverage_status: CoverageStatus;
  verified: boolean;
  episode_subset: string;
  notes: string;
}
export interface CoverageState {
  all_seasons_known: boolean;
  rows: CoverageRow[];
}
export const coverageRowsFrom = (v: SeasonCoverageView[]): CoverageRow[] =>
  v.map((c) => ({ season_number: String(c.season_number), coverage_status: c.coverage_status, verified: c.verified, episode_subset: c.episode_subset ?? "", notes: c.notes ?? "" }));
export const emptyCoverage: CoverageState = { all_seasons_known: false, rows: [] };
export const coverageToInput = (rows: CoverageRow[]): SeasonCoverageInput[] =>
  rows
    .filter((r) => /^\d+$/.test(r.season_number.trim()))
    .map((r) => ({
      season_number: Number(r.season_number),
      coverage_status: r.coverage_status,
      verified: r.coverage_status === "UNKNOWN" ? false : r.verified,
      episode_subset: text(r.episode_subset),
      notes: text(r.notes),
    }));

export function CoverageEditor({ value, onChange, name }: { value: CoverageState; onChange: (v: CoverageState) => void; name: string }) {
  const { rows } = value;
  const setRows = (next: CoverageRow[]) => onChange({ all_seasons_known: next.length === 0 ? false : value.all_seasons_known, rows: next });
  const set = (i: number, p: Partial<CoverageRow>) =>
    setRows(rows.map((r, j) => (j === i ? { ...r, ...p, ...(p.coverage_status === "UNKNOWN" ? { verified: false } : {}) } : r)));
  const nextSeason = () => {
    const nums = rows.map((r) => Number(r.season_number)).filter((n) => Number.isInteger(n));
    return String(nums.length ? Math.max(...nums) + 1 : 1);
  };
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border bg-muted/40 p-3">
      <legend className="px-1 text-sm font-medium">Seasons in {name}</legend>
      <p className="text-xs text-muted-foreground">
        List only what the packaging or discs state. Season 0 is specials. Nothing is assumed: seasons you do not list stay unknown.
      </p>
      {rows.map((r, i) => (
        <div key={i} className="grid grid-cols-2 items-start gap-2 rounded-md border bg-card p-2 sm:grid-cols-[5rem_1fr_1fr_auto]">
          <Input aria-label={`${name} season ${i + 1} number`} inputMode="numeric" placeholder="Season" title="0 = specials" value={r.season_number} onChange={(e) => set(i, { season_number: e.target.value })} />
          <Select aria-label={`${name} season ${i + 1} status`} value={r.coverage_status} onChange={(e) => set(i, { coverage_status: e.target.value as CoverageStatus })}>
            {COVERAGE_STATUSES.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Input aria-label={`${name} season ${i + 1} episodes`} placeholder="Episodes (E1–E12)" value={r.episode_subset} onChange={(e) => set(i, { episode_subset: e.target.value })} />
          <Button type="button" variant="ghost" size="sm" aria-label={`Remove season row ${i + 1}`} onClick={() => setRows(rows.filter((_, j) => j !== i))}>
            <Trash2 className="size-4" aria-hidden />
          </Button>
          <label className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="size-5"
              checked={r.verified}
              disabled={r.coverage_status === "UNKNOWN"}
              onChange={(e) => set(i, { verified: e.target.checked })}
              aria-label={`${name} season ${i + 1} verified`}
            />
            Checked against the discs
          </label>
          <div className="col-span-2 sm:col-span-3">
            <Input aria-label={`${name} season ${i + 1} notes`} placeholder="Notes (optional)" value={r.notes} onChange={(e) => set(i, { notes: e.target.value })} />
          </div>
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => setRows([...rows, { season_number: nextSeason(), coverage_status: "COMPLETE", verified: false, episode_subset: "", notes: "" }])}>
        <Plus className="size-4" aria-hidden /> Add season
      </Button>
      <label className="flex min-h-11 items-start gap-3 text-sm">
        <input
          type="checkbox"
          className="mt-0.5 size-5"
          checked={value.all_seasons_known}
          disabled={rows.length === 0}
          onChange={(e) => onChange({ ...value, all_seasons_known: e.target.checked })}
        />
        <span>
          These are all the seasons in this edition
          <span className="block text-xs text-muted-foreground">Leave off if it may include other seasons you have not listed.</span>
        </span>
      </label>
    </fieldset>
  );
}

/* ------------------------------ release contents ------------------------------ */

export interface ContentRow {
  work: WorkRef;
  content_role: ContentRole;
  notes: string;
  coverage: CoverageState;
}
export const contentRowsFrom = (v: ReleaseContentView[]): ContentRow[] =>
  v.map((c) => ({
    work: c.work,
    content_role: c.content_role,
    notes: c.notes ?? "",
    coverage: c.work.type === "TV_SERIES" ? { all_seasons_known: c.all_seasons_known ?? false, rows: coverageRowsFrom(c.season_coverage) } : emptyCoverage,
  }));
export const contentsToInput = (rows: ContentRow[]): ReleaseContentInput[] =>
  rows.map((r) => {
    const base: ReleaseContentInput = { work_id: r.work.id, content_role: r.content_role, notes: text(r.notes) };
    if (r.work.type !== "TV_SERIES") return base;
    const cov = coverageToInput(r.coverage.rows);
    return { ...base, all_seasons_known: cov.length === 0 ? false : r.coverage.all_seasons_known, season_coverage: cov };
  });

function WorkPicker({ exclude, onPick }: { exclude: Set<string>; onPick: (w: WorkRef) => void }) {
  const [q, setQ] = useState("");
  const term = q.trim();
  const results = useQuery({ queryKey: queryKeys.workPicker(term), enabled: term.length >= 2, queryFn: () => m2.searchWorks({ q: term, limit: 8 }) });
  return (
    <div className="flex flex-col gap-2">
      <Input type="search" aria-label="Find a work to add" placeholder="Find a work to add to this release" value={q} onChange={(e) => setQ(e.target.value)} />
      {results.data && results.data.items.length === 0 && <p className="text-sm text-muted-foreground">No works match “{term}”.</p>}
      <ul className="flex flex-col gap-1">
        {results.data?.items.map((w) => (
          <li key={w.id} className="flex items-center justify-between gap-2 rounded-md border bg-card px-3 py-1 text-sm">
            <span>
              {w.title}
              <span className="text-muted-foreground"> · {labelOf(WORK_TYPES, w.type)}{w.original_year ? ` · ${w.original_year}` : ""}</span>
            </span>
            <Button type="button" size="sm" variant="outline" disabled={exclude.has(w.id)} onClick={() => { onPick({ id: w.id, type: w.type as WorkType, title: w.title }); setQ(""); }}>
              <span>{exclude.has(w.id) ? "Added " : "Add "}<span className="sr-only">{w.title}</span></span>
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ContentsEditor({ rows, onChange }: { rows: ContentRow[]; onChange: (r: ContentRow[]) => void }) {
  const set = (i: number, p: Partial<ContentRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">The order here is the order of the works in the release. The first one is the main entry.</p>
      <ol className="flex flex-col gap-3">
        {rows.map((r, i) => (
          <li key={r.work.id} className="flex flex-col gap-2 rounded-md border p-3">
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="font-medium">
                  {i + 1}. {r.work.title}
                </p>
                <p className="text-xs text-muted-foreground">{labelOf(WORK_TYPES, r.work.type)}</p>
              </div>
              <RowControls i={i} n={rows.length} label={r.work.title} canRemove={rows.length > 1} onMove={(d) => onChange(move(rows, i, d))} onRemove={() => onChange(rows.filter((_, j) => j !== i))} />
            </div>
            <div className="grid gap-2 sm:grid-cols-[10rem_1fr]">
              <Select aria-label={`${r.work.title} role`} value={r.content_role} onChange={(e) => set(i, { content_role: e.target.value as ContentRole })}>
                {CONTENT_ROLES.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </Select>
              <Input aria-label={`${r.work.title} notes`} placeholder="Notes (optional)" value={r.notes} onChange={(e) => set(i, { notes: e.target.value })} />
            </div>
            {r.work.type === "TV_SERIES" && <CoverageEditor name={r.work.title} value={r.coverage} onChange={(coverage) => set(i, { coverage })} />}
          </li>
        ))}
      </ol>
      <WorkPicker exclude={new Set(rows.map((r) => r.work.id))} onPick={(work) => onChange([...rows, { work, content_role: "BONUS", notes: "", coverage: emptyCoverage }])} />
    </div>
  );
}
