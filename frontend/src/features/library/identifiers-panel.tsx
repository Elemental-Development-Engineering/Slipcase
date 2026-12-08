import { useFormRequest } from "@/lib/form-request";
import { tapLink } from "@/lib/utils";
import { useAuth } from "@/features/auth/auth";
import { useId, useReducer, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { IdentifierView, InputScheme, WarningModel, WorkType } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { KEY_REJECTED, KeyRejectedNotice } from "@/features/metadata/provider-errors";
import { BARCODE_INPUT_SCHEMES, INPUT_SCHEME_LABELS, RELEASE_INPUT_SCHEMES, WORK_INPUT_SCHEMES } from "@/lib/labels";

interface CollisionMatch {
  kind: "RELEASE" | "WORK";
  id: string;
}

/** Warnings from a write. Identifier collisions list where else the code is stored (never merged). */
export function WarningList({ warnings }: { warnings: WarningModel[] }) {
  return (
    <>
      {warnings.map((w, i) => {
        const matches = w.code === "IDENTIFIER_COLLISION" && Array.isArray(w.details?.["matches"]) ? (w.details?.["matches"] as CollisionMatch[]) : [];
        const rejected = w.code === "PROVIDER_UNAVAILABLE" && w.details?.["reason"] === KEY_REJECTED && typeof w.details["provider"] === "string" ? w.details["provider"] : null;
        return (
          <Alert key={`${w.code}-${i}`} variant="warning">
            <p>{rejected ? <KeyRejectedNotice provider={rejected} /> : w.message}</p>
            {matches.length > 0 && (
              <ul className="mt-1 list-inside list-disc">
                {matches.map((m) => (
                  <li key={`${m.kind}-${m.id}`}>
                    Also on{" "}
                    <Link className={tapLink} to={`/${m.kind === "RELEASE" ? "releases" : "works"}/${m.id}`}>
                      this {m.kind === "RELEASE" ? "edition" : "title"}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Alert>
        );
      })}
    </>
  );
}

export function validationLabel(v: IdentifierView): string {
  if (v.validation_state === "VALID") return "check digit valid";
  if (v.validation_state === "INVALID_CHECKSUM") return "check digit wrong, kept as typed";
  return "not checked";
}

function schemesFor(owner: "RELEASE" | "WORK", workType?: WorkType): InputScheme[] {
  if (owner === "RELEASE") return RELEASE_INPUT_SCHEMES;
  const match: Record<string, InputScheme> = { BOOK: "OPEN_LIBRARY_WORK", FILM: "TMDB_MOVIE", TV_SERIES: "TMDB_TV" };
  return WORK_INPUT_SCHEMES.filter((s) => s === "CUSTOM" || !workType || s === match[workType]);
}

type AddIdentifierState = { kind: "closed" } | { kind: "open" };

interface Props {
  owner: "RELEASE" | "WORK";
  ownerId: string;
  /** Owner revision, sent as If-Match on removal so a stale page cannot delete blindly. */
  revision: number;
  identifiers: IdentifierView[];
  workType?: WorkType;
  /** Called after a change so the page refetches (identifiers bump the owner's revision). */
  onChanged: () => void;
}

export function IdentifiersPanel({ owner, ownerId, revision, identifiers, workType, onChanged }: Props) {
  const { canWriteCatalog } = useAuth();
  const schemes = schemesFor(owner, workType);
  const [add, setAdd] = useReducer((_: AddIdentifierState, next: AddIdentifierState) => next, { kind: "closed" });
  const formId = useId();
  const [scheme, setScheme] = useState<InputScheme>(schemes[0]!);
  const [value, setValue] = useState("");
  const [label, setLabel] = useState("");
  const [addon, setAddon] = useState("");
  const request = useFormRequest<{ warnings: WarningModel[]; notice: string }, { message: string; expected: string }>();
  const removal = useFormRequest<WarningModel[], { id: string; revision: number }>();
  const busy = request.busy || removal.busy;
  const invalid = request.state.status === "confirm" ? request.state.value : null;
  const confirmDelete = removal.state.status === "confirm" ? removal.state.value : null;
  const added = request.state.status === "saved" ? request.state.result : null;
  const removedWarnings = removal.state.status === "saved" ? removal.state.result : [];
  const toggle = useRef<HTMLButtonElement>(null);
  const keys = useRef(new SubmissionKey());
  const delKey = useRef(new SubmissionKey());
  const barcode = BARCODE_INPUT_SCHEMES.has(scheme);

  function closeAdd() {
    setAdd({ kind: "closed" });
    setValue("");
    setLabel("");
    setAddon("");
    keys.current.reset();
    toggle.current?.focus();
  }

  async function attach(acceptInvalid: boolean) {
    if (busy) return;
    request.begin();
    const body = {
      scheme,
      value: value.trim(),
      source: "MANUAL_ENTRY" as const,
      ...(scheme === "CUSTOM" && label.trim() ? { custom_label: label.trim() } : {}),
      ...(barcode && addon.trim() ? { addon: addon.trim() } : {}),
      accept_invalid: acceptInvalid,
    };
    try {
      const res = await m2.attachIdentifier(owner, ownerId, body, keys.current.for(body));
      closeAdd();
      request.succeed({ warnings: res.warnings, notice: res.created ? "Identifier added." : "That identifier was already attached, so nothing changed." });
      if (res.created) onChanged();
    } catch (e) {
      if (!(e instanceof ApiError)) request.fail(NETWORK_ERROR_MESSAGE);
      else if (e.code === "INVALID_IDENTIFIER") {
        const expected = e.details["expected_check_digit"];
        // A wrong check digit can be kept on purpose; a malformed provider ID cannot.
        if (barcode && typeof expected === "string") request.confirm({ message: e.message, expected });
        else request.fail(null, { value: e.message });
      } else if (e.code === "VALIDATION_FAILED") {
        const map = issuesToMap(e.fieldIssues);
        request.fail(Object.keys(map).length ? null : e.message, map);
      } else request.fail(e.hint ? `${e.message} ${e.hint}` : e.message);
    }
  }

  async function remove(target: { id: string; revision: number }) {
    if (busy) return;
    removal.begin();
    try {
      const res = await m2.deleteIdentifier(target.id, delKey.current.for(target), target.revision);
      delKey.current.reset();
      removal.succeed(res.warnings);
      onChanged();
    } catch (e) {
      if (e instanceof ApiError && (e.isConflict || e.isPreconditionRequired)) {
        removal.fail("This changed elsewhere, so nothing was removed. Reload the page to see the latest identifiers, then try again.");
      } else removal.fail(e instanceof ApiError ? e.message : NETWORK_ERROR_MESSAGE);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!value.trim()) return request.fail(null, { value: "Enter the code." });
    void attach(false);
  }

  return (
    <section className="flex flex-col gap-3" aria-label="Identifiers">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-serif text-lg font-semibold">Identifiers</h2>
        {canWriteCatalog && (
          <Button ref={toggle} type="button" size="sm" variant="outline" aria-expanded={add.kind === "open"} aria-controls={formId} disabled={busy} onClick={() => {
            request.reset();
            if (add.kind === "open") closeAdd();
            else setAdd({ kind: "open" });
          }}>
            {add.kind === "open" ? "Close add identifier" : "+ Add identifier"}
          </Button>
        )}
      </div>
      <div id={formId} hidden={add.kind === "closed" || !canWriteCatalog}>
        {canWriteCatalog && add.kind === "open" && request.error && <Alert variant="danger">{request.error}</Alert>}
        {canWriteCatalog && add.kind === "open" && invalid && (
          <Alert variant="warning">
            <p>{invalid.message}</p>
            {invalid.expected && <p className="mt-1">The check digit should be {invalid.expected}. Rescan or retype it if you can.</p>}
            <Button type="button" className="mt-2" size="sm" variant="outline" disabled={busy} onClick={() => void attach(true)}>
              Keep this code anyway
            </Button>
          </Alert>
        )}
        {canWriteCatalog && add.kind === "open" && <form onChangeCapture={request.reset} onSubmit={onSubmit} className="mt-2 grid gap-3 rounded-xl border bg-card p-3 sm:grid-cols-2" noValidate aria-label="Add identifier">
          <Field label="Kind of identifier" error={request.fields["scheme"]}>
            {(p) => (
              <Select {...p} value={scheme} disabled={busy} onChange={(e) => setScheme(e.target.value as InputScheme)}>
                {schemes.map((s) => (
                  <option key={s} value={s}>
                    {INPUT_SCHEME_LABELS[s]}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Code" error={request.fields["value"]}>
            {(p) => <Input {...p} value={value} disabled={busy} onChange={(e) => setValue(e.target.value)} autoComplete="off" inputMode={barcode ? "numeric" : "text"} />}
          </Field>
          {scheme === "CUSTOM" && (
            <Field label="Label for this code" error={request.fields["custom_label"]}>
              {(p) => <Input {...p} value={label} disabled={busy} onChange={(e) => setLabel(e.target.value)} />}
            </Field>
          )}
          {barcode && (
            <Field label="Add-on digits (optional)" error={request.fields["addon"]} hint="The 2 or 5 extra digits printed beside some barcodes.">
              {(p) => <Input {...p} inputMode="numeric" maxLength={5} value={addon} disabled={busy} onChange={(e) => setAddon(e.target.value)} />}
            </Field>
          )}
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <Button type="submit" disabled={busy}>{request.busy ? "Adding…" : "Add identifier"}</Button>
            <Button type="button" variant="outline" disabled={busy} onClick={() => { request.reset(); closeAdd(); }}>Cancel</Button>
          </div>
        </form>}
      </div>
      {identifiers.length === 0 ? (
        <p className="text-sm text-muted-foreground">No identifiers recorded.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {identifiers.map((id) => (
            <li key={id.id} className="flex flex-wrap items-start justify-between gap-2 rounded-md border bg-card p-2 text-sm">
              <div className="min-w-0 wrap-anywhere">
                <p>
                  <span className="text-muted-foreground">{INPUT_SCHEME_LABELS[(id.scheme as InputScheme)] ?? id.scheme}</span>{" "}
                  <code>{id.normalized_value}</code>
                  {id.isbn_10 && <span className="text-muted-foreground"> · ISBN-10 {id.isbn_10}</span>}
                </p>
                <p className="text-xs text-muted-foreground">
                  {id.custom_label ? `${id.custom_label} · ` : ""}
                  {validationLabel(id)}
                </p>
              </div>
              {!canWriteCatalog ? null : confirmDelete?.id === id.id ? (
                <div className="flex flex-wrap gap-1">
                  <Button type="button" size="sm" variant="danger" disabled={busy} onClick={() => void remove(confirmDelete)}>
                    Confirm remove
                  </Button>
                  <Button type="button" size="sm" variant="outline" onClick={() => removal.reset()}>
                    Keep
                  </Button>
                </div>
              ) : (
                <Button type="button" size="sm" variant="ghost" aria-label={`Remove identifier ${id.normalized_value}`} disabled={busy} onClick={() => removal.confirm({ id: id.id, revision })}>
                  Remove
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {removal.error && <Alert variant="danger">{removal.error}</Alert>}
      {added && <Alert>{added.notice}</Alert>}
      <WarningList warnings={[...(added?.warnings ?? []), ...removedWarnings]} />
    </section>
  );
}
