import { useState, type FormEvent } from "react";
import type { ActivitySession, ActivitySessionCreate, ActivitySessionPatch, ActivityState } from "@/lib/api/activity";
import type { WorkDetail } from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/field";
import { HOLDING_STATUSES, OWNERSHIP_KINDS, labelOf } from "@/lib/labels";
import { isPlanned, isTerminal, localToday, stateLabel, statesFor } from "./model";

/* ------------------------------ Context (edition / copy) ------------------------------ */

/** `""` (none), `h:<holding id>` or `r:<release id>`. */
type ContextValue = string;

export function contextOptions(work: Pick<WorkDetail, "holdings" | "releases">): { value: ContextValue; label: string }[] {
  const copies = work.holdings.map((h) => {
    const where = h.location?.path.join(" › ") ?? h.digital_provider?.label;
    const status = h.status === "OWNED" ? "" : ` · ${labelOf(HOLDING_STATUSES, h.status)}`;
    return { value: `h:${h.id}`, label: `Copy: ${h.release.label}, ${labelOf(OWNERSHIP_KINDS, h.ownership_kind).toLowerCase()}${where ? ` (${where})` : ""}${status}` };
  });
  const editions = work.releases.map((r) => ({ value: `r:${r.id}`, label: `Edition only: ${r.label}` }));
  return [...copies, ...editions];
}

function contextOf(s: Pick<ActivitySession, "holding" | "release"> | null): ContextValue {
  if (s?.holding) return `h:${s.holding.id}`;
  if (s?.release) return `r:${s.release.id}`;
  return "";
}

/** A Holding sets the edition too (the server takes `release_id` from it, INV-17). */
function contextBody(v: ContextValue): { holding_id: string | null; release_id: string | null } {
  if (v.startsWith("h:")) return { holding_id: v.slice(2), release_id: null };
  if (v.startsWith("r:")) return { holding_id: null, release_id: v.slice(2) };
  return { holding_id: null, release_id: null };
}

/* ------------------------------------ Date field ------------------------------------ */

/** An optional date: empty means "not recorded". "Today" is an explicit shortcut, never a default. */
function DateField({ label, value, onChange, error, hint }: { label: string; value: string; onChange: (v: string) => void; error?: string | undefined; hint?: string }) {
  return (
    <Field label={label} error={error} hint={hint}>
      {(p) => (
        <div className="flex flex-wrap items-center gap-2">
          <Input {...p} type="date" className="w-auto min-w-0 flex-1" value={value} onChange={(e) => onChange(e.target.value)} />
          <Button type="button" variant="outline" size="sm" onClick={() => onChange(localToday())} aria-label={`${label}: today`}>
            Today
          </Button>
          {value && (
            <Button type="button" variant="ghost" size="sm" onClick={() => onChange("")} aria-label={`${label}: clear`}>
              Clear
            </Button>
          )}
        </div>
      )}
    </Field>
  );
}

/* ------------------------------------- The form ------------------------------------- */

interface Values {
  state: ActivityState;
  started_on: string;
  completed_on: string;
  context: ContextValue;
  url: string;
}

function clientErrors(v: Values): Record<string, string> {
  const e: Record<string, string> = {};
  if (v.started_on && v.completed_on && v.completed_on < v.started_on) e["completed_on"] = "The end date is before the start date.";
  if (v.url.trim() && !/^https?:\/\/\S+$/i.test(v.url.trim())) e["external_reference_url"] = "Enter a link starting with http:// or https://, or leave it empty.";
  return e;
}

interface CommonProps {
  work: Pick<WorkDetail, "type" | "holdings" | "releases">;
  busy: boolean;
  serverErrors?: Record<string, string>;
  onCancel: () => void;
}

/**
 * Log a session with optional dates and an optional copy or edition (an unowned or borrowed
 * title needs neither, INV-17). Only the fields the user filled in are sent.
 */
export function LogSessionForm({ work, busy, serverErrors = {}, onCancel, onSubmit, personName }: CommonProps & { personName: string; onSubmit: (body: Omit<ActivitySessionCreate, "work_id" | "person_id">) => void }) {
  const states = statesFor(work.type);
  const [v, setV] = useState<Values>({ state: "COMPLETED", started_on: "", completed_on: "", context: "", url: "" });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const options = contextOptions(work);

  function submit(e: FormEvent) {
    e.preventDefault();
    const ce = clientErrors(v);
    setErrors(ce);
    if (Object.keys(ce).length) return;
    const ctx = contextBody(v.context);
    onSubmit({
      state: v.state,
      ...(v.started_on && !isPlanned(v.state) && { started_on: v.started_on }),
      ...(v.completed_on && isTerminal(v.state) && { completed_on: v.completed_on }),
      ...(ctx.holding_id && { holding_id: ctx.holding_id }),
      ...(ctx.release_id && { release_id: ctx.release_id }),
      ...(v.url.trim() && { external_reference_url: v.url.trim() }),
    });
  }
  const err = { ...serverErrors, ...errors };
  return (
    <form onSubmit={submit} className="flex flex-col gap-3 rounded-md border bg-card p-3" noValidate aria-label={`Log for ${personName}`}>
      <Field label="Status" error={err["state"]}>
        {(p) => (
          <Select {...p} value={v.state} onChange={(e) => setV({ ...v, state: e.target.value as ActivityState })}>
            {states.map((s) => (
              <option key={s} value={s}>
                {stateLabel(s, work.type)}
              </option>
            ))}
          </Select>
        )}
      </Field>
      {!isPlanned(v.state) && <DateField label="Started on" value={v.started_on} onChange={(d) => setV({ ...v, started_on: d })} error={err["started_on"]} hint="Optional. Leave empty if you do not know." />}
      {isTerminal(v.state) && <DateField label={v.state === "COMPLETED" ? "Finished on" : "Ended on"} value={v.completed_on} onChange={(d) => setV({ ...v, completed_on: d })} error={err["completed_on"]} hint="Optional. Leave empty if you do not know." />}
      <ContextSelect value={v.context} options={options} onChange={(c) => setV({ ...v, context: c })} error={err["holding_id"] ?? err["release_id"]} />
      <Field label="Link (optional)" error={err["external_reference_url"]} hint="For example a library loan or a streaming page.">
        {(p) => <Input {...p} type="url" inputMode="url" value={v.url} onChange={(e) => setV({ ...v, url: e.target.value })} />}
      </Field>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Log it"}
        </Button>
        <Button type="button" variant="outline" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function ContextSelect({ value, options, onChange, error }: { value: string; options: { value: string; label: string }[]; onChange: (v: string) => void; error?: string | undefined }) {
  return (
    <Field label="Which copy or edition (optional)" error={error} hint="Leave as is for a borrowed or unowned title.">
      {(p) => (
        <Select {...p} value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">No particular copy</option>
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
          {value && !options.some((o) => o.value === value) && <option value={value}>The recorded copy or edition</option>}
        </Select>
      )}
    </Field>
  );
}

/**
 * Correct an existing session's dates, context and link (A10: editable on terminal sessions too).
 * Sends a merge-patch of the changed fields only; the state is changed with the action buttons.
 */
export function EditSessionForm({ session, work, busy, serverErrors = {}, onCancel, onSubmit }: CommonProps & { session: ActivitySession; onSubmit: (body: ActivitySessionPatch) => void }) {
  const initial: Values = {
    state: session.state,
    started_on: session.started_on ?? "",
    completed_on: session.completed_on ?? "",
    context: contextOf(session),
    url: session.external_reference_url ?? "",
  };
  const [v, setV] = useState<Values>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const options = contextOptions(work);

  function submit(e: FormEvent) {
    e.preventDefault();
    const ce = clientErrors(v);
    setErrors(ce);
    if (Object.keys(ce).length) return;
    const body: ActivitySessionPatch = {};
    if (v.started_on !== initial.started_on) body.started_on = v.started_on || null;
    if (v.completed_on !== initial.completed_on) body.completed_on = v.completed_on || null;
    if (v.context !== initial.context) Object.assign(body, contextBody(v.context));
    if (v.url.trim() !== initial.url) body.external_reference_url = v.url.trim() || null;
    if (Object.keys(body).length === 0) return onCancel();
    onSubmit(body);
  }
  const err = { ...serverErrors, ...errors };
  return (
    <form onSubmit={submit} className="flex flex-col gap-3 rounded-md border bg-card p-3" noValidate aria-label="Edit dates and details">
      {!isPlanned(session.state) && <DateField label="Started on" value={v.started_on} onChange={(d) => setV({ ...v, started_on: d })} error={err["started_on"]} />}
      {isTerminal(session.state) && <DateField label={session.state === "COMPLETED" ? "Finished on" : "Ended on"} value={v.completed_on} onChange={(d) => setV({ ...v, completed_on: d })} error={err["completed_on"]} />}
      <ContextSelect value={v.context} options={options} onChange={(c) => setV({ ...v, context: c })} error={err["holding_id"] ?? err["release_id"]} />
      <Field label="Link (optional)" error={err["external_reference_url"]}>
        {(p) => <Input {...p} type="url" inputMode="url" value={v.url} onChange={(e) => setV({ ...v, url: e.target.value })} />}
      </Field>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save changes"}
        </Button>
        <Button type="button" variant="outline" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
