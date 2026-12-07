import { useFormRequest } from "@/lib/form-request";
import { tapLink } from "@/lib/utils";
import { useAuth } from "@/features/auth/auth";
import { useRef, useState, type FormEvent } from "react";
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
  const [scheme, setScheme] = useState<InputScheme>(schemes[0]!);
  const [value, setValue] = useState("");
  const [label, setLabel] = useState("");
  const [addon, setAddon] = useState("");
  type Confirmation = { kind: "invalid"; message: string; expected: string } | { kind: "remove"; id: string };
  const request = useFormRequest<{ warnings: WarningModel[]; notice?: string }, Confirmation>();
  const { busy, error, fields: fieldErr } = request;
  const confirmation = request.state.status === "confirm" ? request.state.value : null;
  const invalid = confirmation?.kind === "invalid" ? confirmation : null;
  const confirmDelete = confirmation?.kind === "remove" ? confirmation.id : null;
  const warnings = request.state.status === "saved" ? request.state.result.warnings : [];
  const notice = request.state.status === "saved" ? request.state.result.notice : null;
  const keys = useRef(new SubmissionKey());
  const delKey = useRef(new SubmissionKey());
  const barcode = BARCODE_INPUT_SCHEMES.has(scheme);

  async function attach(acceptInvalid: boolean) {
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
      keys.current.reset();
      request.succeed({ warnings: res.warnings, notice: res.created ? "Identifier added." : "That identifier was already attached, so nothing changed." });
      if (res.created) {
        setValue("");
        setLabel("");
        setAddon("");
        onChanged();
      }
    } catch (e) {
      if (!(e instanceof ApiError)) request.fail(NETWORK_ERROR_MESSAGE);
      else if (e.code === "INVALID_IDENTIFIER") {
        const expected = e.details["expected_check_digit"];
        // A wrong check digit can be kept on purpose; a malformed provider ID cannot.
        if (barcode && typeof expected === "string") request.confirm({ kind: "invalid", message: e.message, expected });
        else request.fail(null, { value: e.message });
      } else if (e.code === "VALIDATION_FAILED") {
        const map = issuesToMap(e.fieldIssues);
        request.fail(Object.keys(map).length ? null : e.message, map);
      } else request.fail(e.hint ? `${e.message} ${e.hint}` : e.message);

    }
  }

  async function remove(id: string) {
    request.begin();
    try {
      const res = await m2.deleteIdentifier(id, delKey.current.for(id), revision);
      delKey.current.reset();
      request.succeed({ warnings: res.warnings });
      onChanged();
    } catch (e) {
      if (e instanceof ApiError && (e.isConflict || e.isPreconditionRequired)) {
        request.fail("This changed elsewhere, so nothing was removed. Reload the page to see the latest identifiers, then try again.");
      } else request.fail(e instanceof ApiError ? e.message : NETWORK_ERROR_MESSAGE);

    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!value.trim()) return request.fail(null, { value: "Enter the code." });
    void attach(false);
  }

  return (
    <section className="flex flex-col gap-3" aria-label="Identifiers">
      <h3 className="text-sm font-medium">Identifiers</h3>
      {identifiers.length === 0 ? (
        <p className="text-sm text-muted-foreground">No identifiers recorded.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {identifiers.map((id) => (
            <li key={id.id} className="flex items-start justify-between gap-2 rounded-md border bg-card p-2 text-sm">
              <div>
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
              {!canWriteCatalog ? null : confirmDelete === id.id ? (
                <div className="flex gap-1">
                  <Button type="button" size="sm" variant="danger" disabled={busy} onClick={() => void remove(id.id)}>
                    Confirm remove
                  </Button>
                  <Button type="button" size="sm" variant="outline" onClick={() => request.reset()}>
                    Keep
                  </Button>
                </div>
              ) : (
                <Button type="button" size="sm" variant="ghost" aria-label={`Remove identifier ${id.normalized_value}`} onClick={() => request.confirm({ kind: "remove", id: id.id })}>
                  Remove
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {error && <Alert variant="danger">{error}</Alert>}
      {notice && <Alert>{notice}</Alert>}
      <WarningList warnings={warnings} />
      {canWriteCatalog && invalid && (
        <Alert variant="warning">
          <p>{invalid.message}</p>
          {invalid.expected && <p className="mt-1">The check digit should be {invalid.expected}. Rescan or retype it if you can.</p>}
          <Button type="button" className="mt-2" size="sm" variant="outline" disabled={busy} onClick={() => void attach(true)}>
            Keep this code anyway
          </Button>
        </Alert>
      )}
      {canWriteCatalog && <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[12rem_1fr_auto] sm:items-end" noValidate aria-label="Add identifier">
        <Field label="Kind of identifier" error={fieldErr["scheme"]}>
          {(p) => (
            <Select {...p} value={scheme} onChange={(e) => { setScheme(e.target.value as InputScheme); request.reset(); }}>
              {schemes.map((s) => (
                <option key={s} value={s}>
                  {INPUT_SCHEME_LABELS[s]}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Code" error={fieldErr["value"]}>
          {(p) => <Input {...p} value={value} onChange={(e) => { setValue(e.target.value); request.reset(); }} autoComplete="off" inputMode={barcode ? "numeric" : "text"} />}
        </Field>
        <Button type="submit" disabled={busy} className="sm:mb-0">
          {busy ? "Adding…" : "Add identifier"}
        </Button>
        {scheme === "CUSTOM" && (
          <Field label="Label for this code" error={fieldErr["custom_label"]}>
            {(p) => <Input {...p} value={label} onChange={(e) => setLabel(e.target.value)} />}
          </Field>
        )}
        {barcode && (
          <Field label="Add-on digits (optional)" error={fieldErr["addon"]} hint="The 2 or 5 extra digits printed beside some barcodes.">
            {(p) => <Input {...p} inputMode="numeric" maxLength={5} value={addon} onChange={(e) => setAddon(e.target.value)} />}
          </Field>
        )}
      </form>}
    </section>
  );
}
