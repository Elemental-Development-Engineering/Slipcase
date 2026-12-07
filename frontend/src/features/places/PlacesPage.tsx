import { useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { FormatKind, MediaFormatView } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { FORMAT_KINDS, PROVIDER_KINDS, labelOf } from "@/lib/labels";
import { REFERENCE_KEYS } from "@/lib/reference";
import { CreateLocationForm, CreateProviderForm } from "./PlacePages";

/* ----------------------------------- Locations ----------------------------------- */

function LocationsAdmin() {
  const q = useQuery({ queryKey: ["locations"], queryFn: () => m2.listLocations(), retry: false });
  return (
    <section className="flex flex-col gap-3" aria-label="Locations">
      <h2 className="text-lg font-medium">Locations</h2>
      <p className="text-sm text-muted-foreground">Rooms, shelves and boxes. Moving one moves everything inside it; copies keep pointing at it.</p>
      {q.isError && <Alert variant="danger">Could not load locations.</Alert>}
      {q.data && q.data.items.length === 0 && <p className="text-sm text-muted-foreground">No locations yet.</p>}
      {q.data && q.data.total > q.data.items.length && <p className="text-sm text-muted-foreground">Showing {q.data.items.length} of {q.data.total}</p>}
      {q.data && q.data.items.length > 0 && (
        <ul className="flex flex-col">
          {q.data.items.map((l) => (
            <li key={l.id} style={{ paddingLeft: `${(l.depth - 1) * 1.25}rem` }}>
              <Link className="inline-flex min-h-11 items-center gap-2 underline" to={`/locations/${l.id}`}>
                {l.name}
              </Link>
              <span className="text-xs text-muted-foreground"> {l.holding_count} here{l.child_count > 0 ? `, ${l.total_holding_count} in total` : ""}</span>
            </li>
          ))}
        </ul>
      )}
      <CreateLocationForm />
    </section>
  );
}

/* ----------------------------------- Providers ----------------------------------- */

function ProvidersAdmin() {
  const q = useQuery({ queryKey: ["providers"], queryFn: () => m2.listProviders(), retry: false });
  return (
    <section className="flex flex-col gap-3" aria-label="Digital providers">
      <h2 className="text-lg font-medium">Digital providers</h2>
      <p className="text-sm text-muted-foreground">Where digital copies live: a storefront account or your own storage.</p>
      {q.isError && <Alert variant="danger">Could not load providers.</Alert>}
      {q.data && q.data.items.length === 0 && <p className="text-sm text-muted-foreground">No providers yet.</p>}
      {q.data && q.data.total > q.data.items.length && <p className="text-sm text-muted-foreground">Showing {q.data.items.length} of {q.data.total}</p>}
      {q.data && q.data.items.length > 0 && (
        <ul className="flex flex-col">
          {q.data.items.map((p) => (
            <li key={p.id}>
              <Link className="inline-flex min-h-11 items-center underline" to={`/providers/${p.id}`}>
                {p.label}
              </Link>
              <span className="text-xs text-muted-foreground"> {labelOf(PROVIDER_KINDS, p.kind)} · {p.holding_count} here</span>
            </li>
          ))}
        </ul>
      )}
      <CreateProviderForm />
    </section>
  );
}

/* ------------------------------------ Formats ------------------------------------ */

function CustomFormatRow({ f }: { f: MediaFormatView }) {
  const qc = useQueryClient();
  const [name, setName] = useState(f.display_name);
  const [order, setOrder] = useState(String(f.sort_order));
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const keys = useRef(new SubmissionKey());

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(false);
    const sort = /^\d{1,7}$/.test(order.trim()) ? Number(order.trim()) : null;
    if (sort === null) return setError("Order must be a whole number from 0 to 1000000.");
    const body = { ...(name.trim() !== f.display_name && { display_name: name.trim() }), ...(sort !== f.sort_order && { sort_order: sort }) };
    if (Object.keys(body).length === 0) return;
    setBusy(true);
    try {
      await m2.patchMediaFormat(f.code, body, keys.current.for(body));
      keys.current.reset();
      setSaved(true);
      for (const k of REFERENCE_KEYS) void qc.invalidateQueries({ queryKey: [...k] });
    } catch (err) {
      if (err instanceof ApiError) setError(err.code === "VALIDATION_FAILED" && err.fieldIssues[0] ? err.fieldIssues[0].message : err.message);
      else setError(NETWORK_ERROR_MESSAGE);
    } finally {
      setBusy(false);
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
  const qc = useQueryClient();
  const [suffix, setSuffix] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<FormatKind>("PHYSICAL");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const keys = useRef(new SubmissionKey());

  async function submit(e: FormEvent) {
    e.preventDefault();
    setErrors({});
    setError(null);
    const body = { code: `CUSTOM_${suffix.trim().toUpperCase()}`, display_name: name.trim(), kind, sort_order: 1000 };
    setBusy(true);
    try {
      await m2.createMediaFormat(body, keys.current.for(body));
      keys.current.reset();
      setSuffix("");
      setName("");
      for (const k of REFERENCE_KEYS) void qc.invalidateQueries({ queryKey: [...k] });
    } catch (err) {
      if (!(err instanceof ApiError)) setError(NETWORK_ERROR_MESSAGE);
      else if (err.code === "VALIDATION_FAILED") {
        const map = issuesToMap(err.fieldIssues);
        setErrors(map);
        if (Object.keys(map).length === 0) setError(err.message);
      } else setError(err.message);
    } finally {
      setBusy(false);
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
  const q = useQuery({ queryKey: ["media-formats"], queryFn: () => m2.listMediaFormats(), retry: false });
  const builtIn = q.data?.items.filter((f) => f.built_in) ?? [];
  const custom = q.data?.items.filter((f) => !f.built_in) ?? [];
  return (
    <section className="flex flex-col gap-3" aria-label="Media formats">
      <h2 className="text-lg font-medium">Media formats</h2>
      {q.isError && <Alert variant="danger">Could not load formats.</Alert>}
      {custom.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Custom formats">
          {custom.map((f) => (
            <CustomFormatRow key={f.code} f={f} />
          ))}
        </ul>
      )}
      <CreateFormatForm />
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

type Tab = "locations" | "providers" | "formats";
const TABS: { id: Tab; label: string }[] = [
  { id: "locations", label: "Locations" },
  { id: "providers", label: "Digital providers" },
  { id: "formats", label: "Formats" },
];

/** Places: where copies live (locations, digital providers) plus custom media formats. Needs `catalog:write`. */
export function PlacesPage() {
  const [tab, setTab] = useState<Tab>("locations");
  return (
    <div className="flex flex-col gap-6">
      <h1 className="font-serif text-2xl">Places</h1>
      <div role="tablist" aria-label="Places sections" className="flex flex-wrap gap-1">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`places-tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`places-panel-${t.id}`}
            className={`min-h-11 rounded-md px-3 text-sm ${tab === t.id ? "bg-muted font-medium" : "hover:bg-muted"}`}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`places-panel-${tab}`} aria-labelledby={`places-tab-${tab}`}>
        {tab === "locations" && <LocationsAdmin />}
        {tab === "providers" && <ProvidersAdmin />}
        {tab === "formats" && <FormatsAdmin />}
      </div>
    </div>
  );
}
