import { queryKeys } from "@/lib/api/query-keys";
import { useId, useReducer, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Lock } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import { metadata, type Candidate } from "@/lib/api/metadata";
import { attributionFor } from "@/features/about/providers";
import {
  CONFIDENCE_LABELS,
  FIELD_LABELS,
  buildAccept,
  currentValue,
  editedValue,
  fieldLabel,
  formatValue,
  isEditableValue,
  isEditionLevel,
  isProtected,
  providerName,
  sameValue,
} from "./candidate-model";

export interface CandidateTarget {
  workId?: string | undefined;
  releaseId?: string | undefined;
}

export const candidateTitle = (c: Candidate): string =>
  formatValue(c.suggested["work.title"]?.value) || formatValue(c.suggested["release.display_name"]?.value) || c.provider_item_id || "Untitled suggestion";

const fieldOrder = (f: string): number => {
  const i = Object.keys(FIELD_LABELS).indexOf(f);
  return i === -1 ? 999 : i;
};

/** "This product uses the TMDB API but is not endorsed or certified by TMDB." */
const TMDB_NOTICE = attributionFor("tmdb");

/** Source line shown with every candidate (provider terms: attribution wherever the data is shown). */
export function Attribution({ c }: { c: Candidate }) {
  const text = c.provenance.attribution || attributionFor(c.provider);
  // TMDB's terms need this notice with its data; the backend's attribution already carries it.
  const needsTmdbNotice = c.provider === "tmdb" && !text.includes(TMDB_NOTICE);
  return (
    <p className="text-xs text-muted-foreground" data-testid="attribution">
      {text}
      {needsTmdbNotice && ` ${TMDB_NOTICE}`}
    </p>
  );
}

export function ConfidenceBadge({ c }: { c: Candidate }) {
  return <span className="rounded-full border px-2 py-0.5 text-xs">{CONFIDENCE_LABELS[c.confidence_category]}</span>;
}

/**
 * One provider suggestion with a field-by-field merge preview. Candidates are never merged with each
 * other: the caller renders one card per candidate, so conflicting suggestions stay side by side.
 */
export function CandidateCard({
  candidate: c,
  target = {},
  canWrite = false,
  editable = false,
  onDecided,
}: {
  candidate: Candidate;
  target?: CandidateTarget;
  /** `catalog:write`. Without it the card is read-only: no field choices, no Accept or Decline. */
  canWrite?: boolean;
  /** Let the person correct a text or number suggestion before accepting it (`edited_values`). */
  editable?: boolean;
  onDecided?: (message: string) => void;
}) {
  const qc = useQueryClient();
  const uid = useId();
  const workId = c.matched_work_id ?? target.workId;
  const releaseId = c.matched_release_id ?? target.releaseId;
  const work = useQuery({ queryKey: queryKeys.work.detail(workId), queryFn: () => m2.getWork(workId!), enabled: !!workId, retry: false });
  const release = useQuery({ queryKey: queryKeys.release.detail(releaseId), queryFn: () => m2.getRelease(releaseId!), enabled: !!releaseId, retry: false });
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  /** The person's text per editable field (absent: untouched, the suggestion is used). */
  const [edits, setEdits] = useState<Record<string, string>>({});
  type Action = { kind: "idle" | "submitting" } | { kind: "conflict" | "danger" | "warning"; text: string };
  const [action, setAction] = useReducer((_: Action, next: Action) => next, { kind: "idle" });
  const busy = action.kind === "submitting";
  const alert = "text" in action ? action : null;
  const acceptKey = useRef(new SubmissionKey());
  const declineKey = useRef(new SubmissionKey());

  const fields = Object.keys(c.suggested).sort((a, b) => fieldOrder(a) - fieldOrder(b) || a.localeCompare(b));
  const editionLevel = isEditionLevel(c);
  const hasReleaseFields = fields.some((f) => f.startsWith("release."));

  interface Row {
    field: string;
    current: unknown;
    suggested: unknown;
    changes: boolean;
    locked: boolean;
    blocked: string | null;
    selected: boolean;
  }
  const rows: Row[] = fields.map((field) => {
    const scope = field.startsWith("work.") ? "work" : "release";
    const loaded = scope === "work" ? work.data : release.data;
    const prov = scope === "work" ? work.data?.field_provenance : release.data?.field_provenance;
    const current = currentValue(field, work.data, release.data);
    const suggested = c.suggested[field]!.value;
    const changes = !sameValue(current ?? null, suggested);
    let blocked: string | null = null;
    if (field === "release.identifiers") blocked = "Added when you create a new entry from this suggestion.";
    else if (scope === "work" ? !workId : !releaseId) blocked = scope === "work" ? "Open the title to apply this." : "Open the edition to apply this.";
    else if (loaded === undefined) blocked = "Loading current value…";
    else if (!changes) blocked = "Already the same.";
    // A row that cannot be applied at all is never "locked": an overwrite box there would do nothing.
    const locked = blocked === null && isProtected(field, current, prov);
    const defaultSelected = blocked === null && !locked;
    return { field, current, suggested, changes, locked, blocked, selected: picked[field] ?? defaultSelected };
  });
  const chosen = rows.filter((r) => r.selected && r.blocked === null);
  // An AI value taken as-is into a Verified entry marks it Needs verification (§14.1 I22); an edited value does not.
  const downgrades =
    c.source_kind === "AI" &&
    chosen.some((r) => (r.field.startsWith("work.") ? work.data?.metadata_state : release.data?.metadata_state) === "VERIFIED" && editedValue(r.suggested, edits[r.field]) === undefined);

  async function refresh() {
    await Promise.all([
      qc.invalidateQueries({ queryKey: queryKeys.work.all }),
      qc.invalidateQueries({ queryKey: queryKeys.release.all }),
      qc.invalidateQueries({ queryKey: queryKeys.candidates.all }),
      qc.invalidateQueries({ queryKey: queryKeys.library.all }),
    ]);
  }

  async function accept() {
    const body = buildAccept(
      c,
      chosen.map((r) => ({ field: r.field, selected: true, overwrite: r.locked, edited: editedValue(r.suggested, edits[r.field]) })),
      { work: work.data?.revision, release: release.data?.revision },
      { workId: target.workId, releaseId: target.releaseId },
    );
    if (!body) return;
    if (busy) return;
    setAction({ kind: "submitting" });
    try {
      const res = await metadata.accept(c.id, body, acceptKey.current.for(body));
      acceptKey.current.reset();
      await refresh();
      const applied = res.applied.map(fieldLabel).join(", ");
      const downgraded = res.warnings.some((w) => w.code === "AI_VALUE_DOWNGRADED_VERIFIED");
      const summary = res.applied.length ? `Applied ${applied} from ${providerName(c.provider)}.` : "Nothing needed changing.";
      setAction({ kind: "idle" });
      onDecided?.(downgraded ? `${summary} This entry is now marked Needs verification.` : summary);
    } catch (e) {
      if (!(e instanceof ApiError)) return setAction({ kind: "danger", text: NETWORK_ERROR_MESSAGE });
      if (e.isConflict || e.isPreconditionRequired) {
        // Refetch so the preview shows what is there now; the user reviews and accepts again.
        await refresh();
        setPicked({});
        setEdits({});
        setAction({ kind: "conflict", text: "This item changed since you opened it. The latest values are shown below; review them and accept again." });
      } else if (e.code === "CANDIDATE_NOT_OPEN") {
        await refresh();
        setAction({ kind: "warning", text: "This suggestion was already used, declined or has expired." });
      } else if (e.fieldIssues.some((i) => i.code === "user_confirmed_field") || e.code === "user_confirmed_field") {
        await refresh();
        setAction({ kind: "warning", text: "A field you confirmed is protected. Tick “Overwrite my confirmed value” for it if you want to replace it." });
      } else if (e.fieldIssues.length > 0) {
        setAction({ kind: "danger", text: e.fieldIssues.map((i) => i.message).join(" ") });
      } else {
        setAction({ kind: "danger", text: e.hint ? `${e.message} ${e.hint}` : e.message });
      }

    }
  }

  async function decline() {
    if (busy) return;
    setAction({ kind: "submitting" });
    try {
      await metadata.decline(c.id, declineKey.current.for({ decline: c.id }));
      declineKey.current.reset();
      await qc.invalidateQueries({ queryKey: queryKeys.candidates.all });
      setAction({ kind: "idle" });
      onDecided?.("Suggestion declined. Nothing was changed.");
    } catch (e) {
      setAction({ kind: "danger", text: e instanceof ApiError ? e.message : NETWORK_ERROR_MESSAGE });

    }
  }

  const title = candidateTitle(c);
  return (
    <section className="flex flex-col gap-3 rounded-md border bg-card p-4" aria-label={`Suggestion from ${providerName(c.provider)}: ${title}`} data-testid="candidate-card">
      <header className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-medium">{title}</h3>
          <ConfidenceBadge c={c} />
          <span className="text-xs text-muted-foreground">{providerName(c.provider)}</span>
        </div>
        <Attribution c={c} />
        {!editionLevel && hasReleaseFields && (
          <p className="text-xs text-muted-foreground">The provider could not tie this to your exact edition, so edition details are unconfirmed.</p>
        )}
      </header>

      {alert && (
        <Alert variant={alert.kind === "danger" ? "danger" : "warning"} data-testid="candidate-alert">
          {alert.text}
        </Alert>
      )}

      <ul className="flex flex-col gap-2">
        {rows.map((r) => {
          const id = `${uid}-${r.field}`;
          const ev = c.suggested[r.field]!;
          return (
            <li key={r.field} className="rounded-md border p-2 text-sm" data-field={r.field}>
              <div className="flex items-start gap-2">
                {r.blocked === null && canWrite ? (
                  <label className="-my-1 flex min-h-11 min-w-11 shrink-0 items-center justify-center">
                    <input
                      id={id}
                      type="checkbox"
                      className="size-5"
                      checked={r.selected}
                      disabled={busy}
                      aria-label={r.locked ? `Overwrite my confirmed ${fieldLabel(r.field).toLowerCase()}` : `Use suggested ${fieldLabel(r.field).toLowerCase()}`}
                      onChange={(e) => setPicked({ ...picked, [r.field]: e.target.checked })}
                    />
                  </label>
                ) : (
                  <span className="inline-block size-11 shrink-0" aria-hidden />
                )}
                <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <p className="font-medium">
                    {fieldLabel(r.field)}
                    {r.locked && (
                      <span className="ml-2 inline-flex items-center gap-1 text-xs font-normal text-muted-foreground" data-testid="locked">
                        <Lock className="size-3" aria-hidden /> Confirmed by you; kept unless you overwrite it
                      </span>
                    )}
                  </p>
                  <p className="break-words text-muted-foreground">
                    Now: <span className="text-foreground">{formatValue(r.current) || "empty"}</span>
                  </p>
                  <p className="break-words">
                    Suggested: <span className="font-medium">{formatValue(r.suggested) || "empty"}</span>{" "}
                    <span className="text-xs text-muted-foreground">({CONFIDENCE_LABELS[ev.confidence]})</span>
                  </p>
                  {editable && canWrite && r.blocked === null && isEditableValue(r.suggested) && (
                    <div className="flex flex-col gap-1" data-testid="candidate-edit">
                      <Input
                        aria-label={`${fieldLabel(r.field)} to apply`}
                        value={edits[r.field] ?? String(r.suggested)}
                        inputMode={typeof r.suggested === "number" ? "numeric" : undefined}
                        autoComplete="off"
                        disabled={busy || !r.selected}
                        onChange={(e) => setEdits({ ...edits, [r.field]: e.target.value })}
                      />
                      {editedValue(r.suggested, edits[r.field]) !== undefined && <p className="text-xs">Edited: saved as your own value, not the suggestion&apos;s.</p>}
                    </div>
                  )}
                  {ev.evidence && <p className="break-words text-xs text-muted-foreground">Evidence: {ev.evidence}</p>}
                  {r.locked && canWrite && <p className="text-xs">Tick the box to replace your value with the suggestion.</p>}
                  {r.blocked && <p className="text-xs text-muted-foreground">{r.blocked}</p>}
                </div>
              </div>
            </li>
          );
        })}
      </ul>

      {canWrite && downgrades && (
        <Alert variant="warning" data-testid="ai-downgrade-warning">
          Accepting AI values marks this entry Needs verification.
        </Alert>
      )}

      {canWrite && (
        <div className="flex flex-wrap gap-2">
          <Button type="button" disabled={busy || chosen.length === 0} onClick={() => void accept()}>
            {busy ? "Working…" : chosen.length === 0 ? "Choose fields to accept" : `Accept ${chosen.length} field${chosen.length === 1 ? "" : "s"}`}
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => void decline()}>
            Decline
          </Button>
        </div>
      )}
    </section>
  );
}
