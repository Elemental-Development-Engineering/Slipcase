import { queryKeys } from "@/lib/api/query-keys";
import { safeHttpUrl } from "@/lib/safe-http-url";
import { tapLink } from "@/lib/utils";
import { useId, useReducer, useState, type FormEvent, type ReactNode } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { DigitalProviderView, LocationDetail, ProviderKind } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/field";
import { useAuth } from "@/features/auth/auth";
import { useReferenceData } from "@/lib/reference";
import { PROVIDER_KINDS, labelOf } from "@/lib/labels";
import { diffPatch, textOrNull, useSave } from "@/features/library/edit-support";
import { FailureView, FormActions } from "@/features/library/form-bits";
import { useDetailEditor } from "@/features/library/detail-layout";

type AddForm = { kind: "collapsed" } | { kind: "expanded" };

function toggleAddForm(state: AddForm): AddForm {
  return state.kind === "collapsed" ? { kind: "expanded" } : { kind: "collapsed" };
}

export function AddPlaceForm({ label, children }: { label: string; children: ReactNode }) {
  const [state, toggle] = useReducer(toggleAddForm, { kind: "collapsed" });
  const id = useId();
  return (
    <>
      <Button type="button" variant="outline" className="self-start" aria-expanded={state.kind === "expanded"} aria-controls={id} onClick={toggle}>
        {state.kind === "collapsed" ? `+ ${label}` : "Hide form"}
      </Button>
      <div id={id} hidden={state.kind === "collapsed"}>{children}</div>
    </>
  );
}

export function PlaceRow({ to, name, count, detail, indent = 0 }: { to: string; name: string; count?: string; detail?: string; indent?: number }) {
  return (
    <li className="min-w-0 rounded-xl border bg-card px-3.5 py-2" style={{ marginInlineStart: `${indent}rem` }}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Link className="inline-flex min-h-11 min-w-11 items-center font-medium wrap-anywhere underline" to={to}>{name}</Link>
        {detail && <span className="text-xs text-muted-foreground">{detail}</span>}
        {count && <span className="rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">{count}</span>}
      </div>
    </li>
  );
}

/** Refresh everything that lists or names locations/providers. */
function useInvalidatePlaces() {
  const qc = useQueryClient();
  return () => {
    const affected = [queryKeys.locations, queryKeys.location.all, queryKeys.providers, queryKeys.provider.all,
      queryKeys.reference, queryKeys.work.all, queryKeys.release.all, queryKeys.holding.all, queryKeys.library.all];
    for (const queryKey of affected) void qc.invalidateQueries({ queryKey });
  };
}

function parseOrder(s: string): number | null {
  return /^\d{1,7}$/.test(s.trim()) ? Number(s.trim()) : null;
}
const ORDER_ERROR = "Enter a whole number from 0 to 1000000.";

/* ------------------------------- Locations ------------------------------- */

export function CreateLocationForm({ parentId = null, onDone }: { parentId?: string | null; onDone?: () => void }) {
  const ref = useReferenceData();
  const invalidate = useInvalidatePlaces();
  const [name, setName] = useState("");
  const [parent, setParent] = useState(parentId ?? "");
  const [order, setOrder] = useState("0");
  const [clientErr, setClientErr] = useState<Record<string, string>>({});
  const { busy, failure, save } = useSave(() => {
    setName("");
    onDone?.();
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const sort = parseOrder(order);
    if (sort === null) return setClientErr({ sort_order: ORDER_ERROR });
    setClientErr({});
    const body = { name: name.trim(), parent_id: parent || null, sort_order: sort };
    void save(body, async (idem) => {
      await m2.createLocation(body, idem);
      invalidate();
    });
  }
  const e = { ...(failure?.fields ?? {}), ...clientErr };
  return (
    <form onSubmit={onSubmit} className="grid gap-3 rounded-md border bg-card p-3 sm:grid-cols-[1fr_1fr_6rem_auto] sm:items-end" noValidate aria-label="Add location">
      {failure?.message && <div className="sm:col-span-4"><Alert variant="danger">{failure.message}</Alert></div>}
      <Field label="New location name" error={e["name"]}>{(p) => <Input {...p} value={name} onChange={(ev) => setName(ev.target.value)} />}</Field>
      <Field label="Inside" error={e["parent_id"]}>
        {(p) => (
          <Select {...p} value={parent} onChange={(ev) => setParent(ev.target.value)}>
            <option value="">Top level</option>
            {(ref.data?.locations ?? []).map((l) => (
              <option key={l.id} value={l.id}>
                {l.path.join(" › ")}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Order" error={e["sort_order"]}>{(p) => <Input {...p} inputMode="numeric" value={order} onChange={(ev) => setOrder(ev.target.value)} />}</Field>
      <Button type="submit" disabled={busy || !name.trim()}>
        {busy ? "Adding…" : "Add location"}
      </Button>
    </form>
  );
}

function LocationEditForm({ loc, onClose, onReload }: { loc: LocationDetail; onClose: () => void; onReload: () => void }) {
  const ref = useReferenceData();
  const invalidate = useInvalidatePlaces();
  const initial = { name: loc.name, parent_id: loc.parent_id ?? "", sort_order: String(loc.sort_order), notes: loc.notes ?? "" };
  const [f, setF] = useState(initial);
  const [clientErr, setClientErr] = useState<Record<string, string>>({});
  const { busy, failure, save } = useSave(onClose);
  // A location cannot move inside itself or its own descendants (INV-13); hide those choices.
  const options = (ref.data?.locations ?? []).filter((l) => l.id !== loc.id && !(l.path.length > loc.path.length && loc.path.every((p, i) => l.path[i] === p)));

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const sort = parseOrder(f.sort_order);
    if (sort === null) return setClientErr({ sort_order: ORDER_ERROR });
    setClientErr({});
    const norm = (v: typeof f, s: number) => ({ name: v.name.trim(), parent_id: v.parent_id || null, sort_order: s, notes: textOrNull(v.notes) });
    const body = diffPatch(norm(initial, loc.sort_order), norm(f, sort));
    if (Object.keys(body).length === 0) return onClose();
    void save({ rev: loc.revision, body }, async (idem) => {
      await m2.patchLocation(loc.id, loc.revision, body, idem);
      invalidate();
    });
  }
  const e = { ...(failure?.fields ?? {}), ...clientErr };
  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4 rounded-md border bg-card p-4" noValidate aria-label="Edit location">
      <FailureView failure={failure} onReload={onReload} />
      <Field label="Name" error={e["name"]}>{(p) => <Input {...p} value={f.name} onChange={(ev) => setF({ ...f, name: ev.target.value })} required />}</Field>
      <Field label="Inside" error={e["parent_id"]}>
        {(p) => (
          <Select {...p} value={f.parent_id} onChange={(ev) => setF({ ...f, parent_id: ev.target.value })}>
            <option value="">Top level</option>
            {options.map((l) => (
              <option key={l.id} value={l.id}>
                {l.path.join(" › ")}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Order among siblings" error={e["sort_order"]}>{(p) => <Input {...p} inputMode="numeric" value={f.sort_order} onChange={(ev) => setF({ ...f, sort_order: ev.target.value })} />}</Field>
      <Field label="Notes" error={e["notes"]}>{(p) => <Textarea {...p} value={f.notes} onChange={(ev) => setF({ ...f, notes: ev.target.value })} />}</Field>
      <FormActions busy={busy} onCancel={onClose} />
    </form>
  );
}

export function LocationPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.location.detail(id), queryFn: () => m2.getLocation(id), retry: false });
  const editor = useDetailEditor(q.refetch);
  const { canWriteCatalog } = useAuth();
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError || !q.data) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return <Alert variant="danger">{notFound ? "That location was not found." : "Could not load this location."} <Link className={tapLink} to="/library">Back to the library</Link></Alert>;
  }
  const l = q.data;
  const editing = editor.state.kind === "edit" && editor.state.record.id === l.id ? editor.state : null;
  return (
    <article className="flex flex-col gap-6">
      {l.ancestors.length > 0 && <nav aria-label="Location path" className="flex flex-wrap items-center gap-1 text-sm wrap-anywhere text-muted-foreground">
        {l.ancestors.map((a) => (
          <span key={a.id}>
            <Link className={tapLink} to={`/locations/${a.id}`}>
              {a.name}
            </Link>{" "}
            ›
          </span>
        ))}
      </nav>}
      <header className="flex flex-wrap items-start justify-between gap-3 rounded-2xl border bg-card p-4">
        <div className="min-w-0 wrap-anywhere">
          <h1 className="font-serif text-3xl leading-tight">{l.name}</h1>
          <p className="text-sm text-muted-foreground">
            {l.holding_count} owned here{l.child_count > 0 ? ` · ${l.total_holding_count} including everything inside` : ""}
          </p>
          {l.notes && <p className="mt-2 max-w-prose text-sm">{l.notes}</p>}
        </div>
        {canWriteCatalog && !editing && (
          <Button variant="outline" size="sm" onClick={() => editor.open(l)}>
            Edit location
          </Button>
        )}
      </header>
      {canWriteCatalog && editing && <LocationEditForm key={editing.formKey} loc={editing.record} onClose={editor.close} onReload={() => void editor.reload()} />}
      <Button asChild variant="outline" className="self-start">
        <Link to={`/library?location_id=${l.id}`}>See what is stored here</Link>
      </Button>
      <section className="flex flex-col gap-2">
        <h2 className="text-lg font-medium">Inside this location</h2>
        {l.children.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing nested here.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {l.children.map((c) => (
              <PlaceRow key={c.id} to={`/locations/${c.id}`} name={c.name} />
            ))}
          </ul>
        )}
        {canWriteCatalog && <AddPlaceForm key={l.id} label="Add location"><CreateLocationForm parentId={l.id} /></AddPlaceForm>}
      </section>
    </article>
  );
}

/* ------------------------------- Providers ------------------------------- */

export function CreateProviderForm({ onDone }: { onDone?: () => void }) {
  const invalidate = useInvalidatePlaces();
  const [label, setLabel] = useState("");
  const [kind, setKind] = useState<ProviderKind>("STOREFRONT");
  const [url, setUrl] = useState("");
  const { busy, failure, save } = useSave(() => {
    setLabel("");
    setUrl("");
    onDone?.();
  });
  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const body = { label: label.trim(), kind, website_url: textOrNull(url) };
    void save(body, async (idem) => {
      await m2.createProvider(body, idem);
      invalidate();
    });
  }
  const e = failure?.fields ?? {};
  return (
    <form onSubmit={onSubmit} className="grid gap-3 rounded-md border bg-card p-3 sm:grid-cols-[1fr_10rem_1fr_auto] sm:items-end" noValidate aria-label="Add provider">
      {failure?.message && <div className="sm:col-span-4"><Alert variant="danger">{failure.message}</Alert></div>}
      <Field label="New provider name" error={e["label"]}>{(p) => <Input {...p} value={label} onChange={(ev) => setLabel(ev.target.value)} />}</Field>
      <Field label="Kind" error={e["kind"]}>
        {(p) => (
          <Select {...p} value={kind} onChange={(ev) => setKind(ev.target.value as ProviderKind)}>
            {PROVIDER_KINDS.map((k) => (
              <option key={k.value} value={k.value}>
                {k.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Website" error={e["website_url"]}>{(p) => <Input {...p} type="url" placeholder="https://" value={url} onChange={(ev) => setUrl(ev.target.value)} />}</Field>
      <Button type="submit" disabled={busy || !label.trim()}>
        {busy ? "Adding…" : "Add provider"}
      </Button>
    </form>
  );
}

function ProviderEditForm({ provider, onClose, onReload }: { provider: DigitalProviderView; onClose: () => void; onReload: () => void }) {
  const invalidate = useInvalidatePlaces();
  const initial = { label: provider.label, kind: provider.kind as string, website_url: provider.website_url ?? "", notes: provider.notes ?? "" };
  const [f, setF] = useState(initial);
  const { busy, failure, save } = useSave(onClose);
  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const norm = (v: typeof f) => ({ label: v.label.trim(), kind: v.kind as ProviderKind, website_url: textOrNull(v.website_url), notes: textOrNull(v.notes) });
    const body = diffPatch(norm(initial), norm(f));
    if (Object.keys(body).length === 0) return onClose();
    void save({ rev: provider.revision, body }, async (idem) => {
      await m2.patchProvider(provider.id, provider.revision, body, idem);
      invalidate();
    });
  }
  const e = failure?.fields ?? {};
  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4 rounded-md border bg-card p-4" noValidate aria-label="Edit provider">
      <FailureView failure={failure} onReload={onReload} />
      <Field label="Name" error={e["label"]}>{(p) => <Input {...p} value={f.label} onChange={(ev) => setF({ ...f, label: ev.target.value })} required />}</Field>
      <Field label="Kind" error={e["kind"]}>
        {(p) => (
          <Select {...p} value={f.kind} onChange={(ev) => setF({ ...f, kind: ev.target.value })}>
            {PROVIDER_KINDS.map((k) => (
              <option key={k.value} value={k.value}>
                {k.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="Website" error={e["website_url"]}>{(p) => <Input {...p} type="url" value={f.website_url} onChange={(ev) => setF({ ...f, website_url: ev.target.value })} />}</Field>
      <Field label="Notes" error={e["notes"]}>{(p) => <Textarea {...p} value={f.notes} onChange={(ev) => setF({ ...f, notes: ev.target.value })} />}</Field>
      <FormActions busy={busy} onCancel={onClose} />
    </form>
  );
}

export function ProviderPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.provider.detail(id), queryFn: () => m2.getProvider(id), retry: false });
  const editor = useDetailEditor(q.refetch);
  const { canWriteCatalog } = useAuth();
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError || !q.data) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return <Alert variant="danger">{notFound ? "That provider was not found." : "Could not load this provider."} <Link className={tapLink} to="/library">Back to the library</Link></Alert>;
  }
  const p = q.data;
  const editing = editor.state.kind === "edit" && editor.state.record.id === p.id ? editor.state : null;
  const website = safeHttpUrl(p.website_url);
  return (
    <article className="flex flex-col gap-6">
      <header className="flex flex-wrap items-start justify-between gap-3 rounded-2xl border bg-card p-4">
        <div className="min-w-0 wrap-anywhere">
          <h1 className="font-serif text-3xl leading-tight">{p.label}</h1>
          <p className="text-sm text-muted-foreground">
            {labelOf(PROVIDER_KINDS, p.kind)} · {p.holding_count} owned here
          </p>
          {p.website_url && (
            <p className="mt-1 text-sm">
              {website ? <a className={tapLink} href={website} rel="noopener noreferrer">
                {p.website_url}
              </a> : p.website_url}
            </p>
          )}
          {p.notes && <p className="mt-2 max-w-prose text-sm">{p.notes}</p>}
          <p className="mt-2 text-xs text-muted-foreground">A provider records where a copy is held. It is not proof of ownership.</p>
        </div>
        {canWriteCatalog && !editing && (
          <Button variant="outline" size="sm" onClick={() => editor.open(p)}>
            Edit provider
          </Button>
        )}
      </header>
      {canWriteCatalog && editing && <ProviderEditForm key={editing.formKey} provider={editing.record} onClose={editor.close} onReload={() => void editor.reload()} />}
      <Button asChild variant="outline" className="self-start">
        <Link to={`/library?digital_provider_id=${p.id}`}>See what is held here</Link>
      </Button>
    </article>
  );
}
