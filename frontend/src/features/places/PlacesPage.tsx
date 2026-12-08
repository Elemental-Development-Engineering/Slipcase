import { useFormRequest } from "@/lib/form-request";
import { queryKeys } from "@/lib/api/query-keys";
import { useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { FormatKind, MediaFormatView } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useRouteTabs } from "@/components/ui/route-tabs";
import { Input, Select } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { FORMAT_KINDS, PROVIDER_KINDS, labelOf } from "@/lib/labels";
import { REFERENCE_KEYS } from "@/lib/reference";
import { AddPlaceForm, CreateLocationForm, CreateProviderForm, PlaceRow } from "./PlacePages";

/* ----------------------------------- Locations ----------------------------------- */

function LocationsAdmin() {
  const q = useQuery({ queryKey: queryKeys.locations, queryFn: () => m2.listLocations(), retry: false });
  return (
    <section className="flex flex-col gap-3" aria-label="Locations">
      <AddPlaceForm label="Add location"><CreateLocationForm /></AddPlaceForm>
      {q.isError && <Alert variant="danger">Could not load locations.</Alert>}
      {q.data && q.data.items.length === 0 && <p className="text-sm text-muted-foreground">No locations yet.</p>}
      {q.data && q.data.total > q.data.items.length && <p className="text-sm text-muted-foreground">Showing {q.data.items.length} of {q.data.total}</p>}
      {q.data && q.data.items.length > 0 && (
        <ul className="flex flex-col gap-2">
          {q.data.items.map((l) => (
            <PlaceRow
              key={l.id}
              to={`/locations/${l.id}`}
              name={l.name}
              indent={Math.min(Math.max(l.depth - 1, 0), 3) * 0.75}
              count={`${l.holding_count} here${l.child_count > 0 ? ` · ${l.total_holding_count} total` : ""}`}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

/* ----------------------------------- Providers ----------------------------------- */

function ProvidersAdmin() {
  const q = useQuery({ queryKey: queryKeys.providers, queryFn: () => m2.listProviders(), retry: false });
  return (
    <section className="flex flex-col gap-3" aria-label="Digital providers">
      <AddPlaceForm label="Add provider"><CreateProviderForm /></AddPlaceForm>
      {q.isError && <Alert variant="danger">Could not load providers.</Alert>}
      {q.data && q.data.items.length === 0 && <p className="text-sm text-muted-foreground">No providers yet.</p>}
      {q.data && q.data.total > q.data.items.length && <p className="text-sm text-muted-foreground">Showing {q.data.items.length} of {q.data.total}</p>}
      {q.data && q.data.items.length > 0 && (
        <ul className="flex flex-col gap-2">
          {q.data.items.map((p) => (
            <PlaceRow key={p.id} to={`/providers/${p.id}`} name={p.label} detail={labelOf(PROVIDER_KINDS, p.kind)} count={`${p.holding_count} here`} />
          ))}
        </ul>
      )}
    </section>
  );
}

/* ------------------------------------ Formats ------------------------------------ */

function CustomFormatRow({ f }: { f: MediaFormatView }) {
  const request = useFormRequest();
  const { busy, error } = request;
  const saved = request.state.status === "saved";
  const qc = useQueryClient();
  const [name, setName] = useState(f.display_name);
  const [order, setOrder] = useState(String(f.sort_order));
  const keys = useRef(new SubmissionKey());

  async function submit(e: FormEvent) {
    e.preventDefault();
    const sort = /^\d{1,7}$/.test(order.trim()) ? Number(order.trim()) : null;
    if (sort === null) return request.fail("Order must be a whole number from 0 to 1000000.");
    const body = { ...(name.trim() !== f.display_name && { display_name: name.trim() }), ...(sort !== f.sort_order && { sort_order: sort }) };
    if (Object.keys(body).length === 0) return;
    request.begin();
    try {
      await m2.patchMediaFormat(f.code, body, keys.current.for(body));
      keys.current.reset();
      request.succeed();
      for (const k of REFERENCE_KEYS) void qc.invalidateQueries({ queryKey: [...k] });
    } catch (err) {
      if (err instanceof ApiError) request.fail(err.code === "VALIDATION_FAILED" && err.fieldIssues[0] ? err.fieldIssues[0].message : err.message);
      else request.fail(NETWORK_ERROR_MESSAGE);
    }
  }
  return (
    <li className="rounded-md border bg-card p-3">
      <form onSubmit={(e) => void submit(e)} className="grid gap-2 sm:grid-cols-[1fr_6rem_auto] sm:items-end" noValidate aria-label={`Edit format ${f.code}`}>
        <Field label={`Name (${f.code})`}>{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
        <Field label="Order">{(p) => <Input {...p} inputMode="numeric" value={order} onChange={(e) => setOrder(e.target.value)} />}</Field>
        <Button type="submit" variant="outline" disabled={busy}>
          Save
        </Button>
        <p className="text-xs text-muted-foreground sm:col-span-3">
          {labelOf(FORMAT_KINDS, f.kind)} · used by {f.release_count} {f.release_count === 1 ? "edition" : "editions"}
        </p>
        {error && <p className="text-sm text-danger sm:col-span-3">{error}</p>}
        {saved && <p className="text-sm sm:col-span-3">Saved.</p>}
      </form>
    </li>
  );
}

function CreateFormatForm() {
  const request = useFormRequest();
  const { busy, error } = request;
  const errors = request.fields;
  const qc = useQueryClient();
  const [suffix, setSuffix] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<FormatKind>("PHYSICAL");
  const keys = useRef(new SubmissionKey());

  async function submit(e: FormEvent) {
    e.preventDefault();
    const body = { code: `CUSTOM_${suffix.trim().toUpperCase()}`, display_name: name.trim(), kind, sort_order: 1000 };
    request.begin();
    try {
      await m2.createMediaFormat(body, keys.current.for(body));
      keys.current.reset();
      request.succeed();
      setSuffix("");
      setName("");
      for (const k of REFERENCE_KEYS) void qc.invalidateQueries({ queryKey: [...k] });
    } catch (err) {
      if (!(err instanceof ApiError)) request.fail(NETWORK_ERROR_MESSAGE);
      else if (err.code === "VALIDATION_FAILED") {
        const map = issuesToMap(err.fieldIssues);
        request.fail(Object.keys(map).length ? null : err.message, map);
      } else request.fail(err.message);
    }
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="grid gap-3 rounded-md border bg-card p-3 sm:grid-cols-[1fr_1fr_9rem_auto] sm:items-end" noValidate aria-label="Add custom format">
      {error && <div className="sm:col-span-4"><Alert variant="danger">{error}</Alert></div>}
      <Field label="Name" error={errors["display_name"]}>{(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
      <Field label="Code" error={errors["code"]} hint="Letters, digits and underscores. Saved as CUSTOM_…">
        {(p) => <Input {...p} value={suffix} onChange={(e) => setSuffix(e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, ""))} maxLength={32} />}
      </Field>
      <Field label="Kind" error={errors["kind"]}>
        {(p) => (
          <Select {...p} value={kind} onChange={(e) => setKind(e.target.value as FormatKind)}>
            {FORMAT_KINDS.map((k) => (
              <option key={k.value} value={k.value}>
                {k.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Button type="submit" disabled={busy || !suffix || !name.trim()}>
        {busy ? "Adding…" : "Add format"}
      </Button>
    </form>
  );
}

function FormatsAdmin() {
  const q = useQuery({ queryKey: queryKeys.formats, queryFn: () => m2.listMediaFormats(), retry: false });
  const builtIn = q.data?.items.filter((f) => f.built_in) ?? [];
  const custom = q.data?.items.filter((f) => !f.built_in) ?? [];
  return (
    <section className="flex flex-col gap-3" aria-label="Media formats">
      <AddPlaceForm label="Add format"><CreateFormatForm /></AddPlaceForm>
      {q.isError && <Alert variant="danger">Could not load formats.</Alert>}
      {custom.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Custom formats">
          {custom.map((f) => (
            <CustomFormatRow key={f.code} f={f} />
          ))}
        </ul>
      )}
      {builtIn.length > 0 && (
        <details>
          <summary className="min-h-11 cursor-pointer text-sm leading-[2.75rem]">Built-in formats ({builtIn.length}, read-only)</summary>
          <ul className="grid gap-1 sm:grid-cols-2" aria-label="Built-in formats">
            {builtIn.map((f) => (
              <li key={f.code} className="text-sm">
                {f.display_name} <span className="text-xs text-muted-foreground">{labelOf(FORMAT_KINDS, f.kind)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

const TABS = [
  { id: "locations", label: "Locations" },
  { id: "providers", label: "Digital providers" },
  { id: "formats", label: "Formats" },
] as const;
const TAB_IDS = TABS.map(({ id }) => id);

/** Places: where copies live (locations, digital providers) plus custom media formats. Needs `catalog:write`. */
export function PlacesPage() {
  const tabs = useRouteTabs(TAB_IDS, "locations");
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <h1 className="font-serif text-2xl">Places</h1>
      {tabs.navigation(TABS, "Places sections", true)}
      {tabs.panel("locations", tabs.tab === "locations" && <LocationsAdmin />)}
      {tabs.panel("providers", tabs.tab === "providers" && <ProvidersAdmin />)}
      {tabs.panel("formats", tabs.tab === "formats" && <FormatsAdmin />)}
    </div>
  );
}
