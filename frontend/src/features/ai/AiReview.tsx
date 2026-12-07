import { useFormRequest } from "@/lib/form-request";
import { queryKeys } from "@/lib/api/query-keys";
import { useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import type { AiAnalysis } from "@/lib/api/ai";
import { metadata, type Candidate } from "@/lib/api/metadata";
import { Attribution, CandidateCard, candidateTitle, type CandidateTarget } from "@/features/metadata/CandidateCard";
import { fieldLabel, formatValue, providerName } from "@/features/metadata/candidate-model";
import { CERTAINTY_LABELS, CHECK_LABELS, LOCATION_LABELS, STATE_LABELS, checkFor, offeredNewEntryFields, suggestedText, SCALAR_FIELDS, type NewEntryChoice, type NewEntryField } from "./ai-model";

/*
 * Everything the model wrote is rendered as plain React text. There is no HTML injection and no link
 * or URL is ever built from model output.
 */

export const AiBadge = () => (
  <span className="rounded-full border border-dashed px-2 py-0.5 text-xs font-medium" data-testid="ai-source-label">
    AI suggestion
  </span>
);

function Evidence({ text, location, certainty }: { text: string; location: keyof typeof LOCATION_LABELS; certainty: keyof typeof CERTAINTY_LABELS }) {
  return (
    <p className="break-words text-xs text-muted-foreground" data-testid="ai-evidence">
      Seen on {LOCATION_LABELS[location] ?? "the item"}: “{text}” ({CERTAINTY_LABELS[certainty] ?? certainty})
    </p>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <li className="flex flex-col gap-0.5 rounded-md border p-2 text-sm">
      <p className="font-medium">{label}</p>
      {children}
    </li>
  );
}

/** What the model read, with evidence and certainty, plus the identifier cross-check. Read-only. */
export function AiResult({ analysis: a }: { analysis: AiAnalysis }) {
  const x = a.extraction;
  const cross = a.cross_check;
  const state = cross?.suggested_metadata_state;
  return (
    <section className="flex flex-col gap-3" aria-label="AI suggestion" data-testid="ai-result">
      <header className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-medium">What the AI read</h3>
          <AiBadge />
        </div>
        <p className="text-xs text-muted-foreground">
          Suggested by {a.model.model} via {a.model.endpoint_host}. It can be wrong. Nothing is saved until you accept it.
        </p>
      </header>
      {x ? (
        <ul className="flex flex-col gap-2">
          {x.title && (
            <Row label="Title">
              <p className="break-words">{x.title.value}</p>
              <Evidence {...x.title.evidence} certainty={x.title.certainty} />
            </Row>
          )}
          {x.type && (
            <Row label="Kind">
              <p>{x.type.value}</p>
              <Evidence {...x.type.evidence} certainty={x.type.certainty} />
            </Row>
          )}
          {x.creators?.map((c, i) => (
            <Row key={`c${i}`} label={`Creator (${c.role.toLowerCase()})`}>
              <p className="break-words">{c.name}</p>
              <Evidence {...c.evidence} certainty={c.certainty} />
            </Row>
          ))}
          {x.identifiers?.map((id, i) => {
            const check = cross?.identifiers.find((k) => k.raw_value === id.raw_value && k.scheme === id.scheme);
            const info = check ? CHECK_LABELS[check.status] : undefined;
            return (
              <Row key={`i${i}`} label={`Code (${id.scheme.replace("_", " ")})`}>
                <p className="break-words">{id.raw_value}</p>
                <Evidence {...id.evidence} certainty={id.certainty} />
                {info && check && (
                  <p
                    className={check.status === "UNCONFIRMED" || check.status === "INVALID" ? "text-sm font-medium text-danger" : "text-sm font-medium"}
                    data-testid="ai-identifier-status"
                    data-status={check.status}
                  >
                    {info.label}: <span className="font-normal">{info.text}</span>
                  </p>
                )}
              </Row>
            );
          })}
          {x.formats?.map((f, i) => (
            <Row key={`f${i}`} label="Format">
              <p className="break-words">{f.code}</p>
              <Evidence {...f.evidence} certainty={f.certainty} />
            </Row>
          ))}
          {x.year && (
            <Row label="Year on this edition">
              <p>{x.year.value}</p>
              <Evidence {...x.year.evidence} certainty={x.year.certainty} />
            </Row>
          )}
          {x.edition && (
            <Row label="Edition">
              <p className="break-words">{x.edition.value}</p>
              <Evidence {...x.edition.evidence} certainty={x.edition.certainty} />
            </Row>
          )}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">The AI did not read anything it could use.</p>
      )}
      {cross?.warnings && cross.warnings.length > 0 && (
        <Alert variant="warning">
          <ul>
            {cross.warnings.map((w) => (
              <li key={`${w.code}${w.message}`}>{w.message}</li>
            ))}
          </ul>
        </Alert>
      )}
      {state && (
        <p className="text-sm" data-testid="ai-state-note">
          If you save this, it is marked <strong>{STATE_LABELS[state]}</strong>. An AI suggestion alone is never marked Verified; you can verify it later by editing.
        </p>
      )}
      {a.provider_candidates.length > 0 && (
        <div className="flex flex-col gap-2" data-testid="ai-provider-candidates">
          <h4 className="text-sm font-medium">A metadata source also knows a code the AI read</h4>
          <ul className="flex flex-col gap-2">
            {a.provider_candidates.map((p) => (
              <li key={p.id} className="rounded-md border p-2 text-sm">
                <p className="break-words font-medium">{candidateTitle(p)}</p>
                <p className="text-xs text-muted-foreground">{providerName(p.provider)}</p>
                <Attribution c={p} />
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

/* ----------------------------------------------- an image of an existing item */

/**
 * The suggestion for a photo that belongs to a Work or Release: the M4 field-by-field review (accept
 * chosen fields, a warning and an explicit tick before it replaces something a person entered, decline).
 */
export function AiExistingReview({ analysis: a, target, onClose }: { analysis: AiAnalysis; target: CandidateTarget; onClose: () => void }) {
  const [done, setDone] = useState<string | null>(null);
  if (done) {
    return (
      <div className="flex flex-col gap-3">
        <Alert data-testid="ai-decided">{done}</Alert>
        <Button type="button" className="self-start" onClick={onClose}>
          Close
        </Button>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      <AiResult analysis={a} />
      {a.candidate ? (
        <div className="flex flex-col gap-2">
          <p className="text-xs text-muted-foreground">Tick the fields to apply, then accept. You can correct a value before accepting it; a value you change is saved as yours, not the AI&apos;s. A value you entered yourself is kept unless you tick it to be overwritten.</p>
          <CandidateCard candidate={a.candidate} target={target} canWrite editable onDecided={setDone} />
        </div>
      ) : (
        <Alert>The AI did not suggest any fields to apply.</Alert>
      )}
      <Button type="button" variant="outline" className="self-start" onClick={onClose}>
        Close without applying
      </Button>
    </div>
  );
}

/* ---------------------------------------------------------- a new entry (prefill) */

/**
 * Field by field: accept or skip, and edit the value, before it is used to prefill the entry form.
 * Nothing is saved here; the person still reviews and submits the form.
 */
export function AiNewEntryReview({
  analysis: a,
  onUse,
  onClose,
  useLabel = "Use these in the form",
}: {
  analysis: AiAnalysis;
  onUse: (c: NewEntryChoice) => void;
  onClose: () => void;
  useLabel?: string;
}) {
  const qc = useQueryClient();
  const c: Candidate | null = a.candidate;
  const fields = c ? offeredNewEntryFields(c) : [];
  const [use, setUse] = useState<Record<string, boolean>>(() => Object.fromEntries(fields.map((f) => [f, true])));
  const [text, setText] = useState<Record<string, string>>(() => Object.fromEntries(fields.filter((f) => SCALAR_FIELDS.includes(f)).map((f) => [f, c ? suggestedText(c, f) : ""])));
  const request = useFormRequest();
  const { error, busy } = request;
  const declineKey = useRef(new SubmissionKey());
  // A photo sent with the request is kept on the new entry only if the person ticks the box (I21; spec §5).
  const photo = a.source.kind === "UPLOAD";
  const [keepPhoto, setKeepPhoto] = useState(false);
  const hasFields = c !== null && fields.length > 0;

  async function decline() {
    if (!c) return onClose();
    request.begin();
    try {
      await metadata.decline(c.id, declineKey.current.for({ decline: c.id }));
      declineKey.current.reset();
      await qc.invalidateQueries({ queryKey: queryKeys.candidates.all });
      request.succeed();
      onClose();
    } catch (e) {
      request.fail(e instanceof ApiError ? e.message : NETWORK_ERROR_MESSAGE);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <AiResult analysis={a} />
      {c && fields.length > 0 ? (
        <fieldset className="flex flex-col gap-2 rounded-md border bg-muted p-3" data-testid="ai-fields">
          <legend className="flex items-center gap-2 px-1 text-sm font-medium">
            Use in the form <AiBadge />
          </legend>
          <p className="text-xs text-muted-foreground">Untick a field to skip it. Edit a value if the AI got it slightly wrong; an edited value counts as yours, not the AI&apos;s.</p>
          {fields.map((f) => {
            const scalar = SCALAR_FIELDS.includes(f);
            const sug = c.suggested[f]!;
            const identifierStatus =
              f === "release.identifiers" && Array.isArray(sug.value)
                ? (sug.value as { scheme: string; value: string }[]).map((i) => ({ i, check: checkFor(a, i.scheme, i.value) }))
                : null;
            return (
              <div key={f} className="flex items-start gap-2" data-field={f}>
                <label className="flex min-h-11 min-w-11 shrink-0 items-center justify-center">
                  <input
                    type="checkbox"
                    className="size-5"
                    checked={use[f] ?? false}
                    aria-label={`Use ${fieldLabel(f).toLowerCase()} from AI`}
                    onChange={(e) => setUse({ ...use, [f]: e.target.checked })}
                  />
                </label>
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <span className="text-sm font-medium">{fieldLabel(f)}</span>
                  {scalar ? (
                    <Input aria-label={`${fieldLabel(f)} (from AI)`} value={text[f] ?? ""} disabled={!use[f]} autoComplete="off" onChange={(e) => setText({ ...text, [f]: e.target.value })} />
                  ) : (
                    <p className="break-words text-sm">{formatValue(sug.value)}</p>
                  )}
                  {identifierStatus?.map(({ i, check }) => (
                    <p key={i.value} className={check?.status === "UNCONFIRMED" ? "text-xs font-medium text-danger" : "text-xs text-muted-foreground"}>
                      {i.value}: {check ? CHECK_LABELS[check.status].label : "not checked"}
                    </p>
                  ))}
                  {sug.evidence && <p className="break-words text-xs text-muted-foreground">Evidence: {sug.evidence}</p>}
                </div>
              </div>
            );
          })}
        </fieldset>
      ) : (
        <Alert>The AI did not suggest any fields to use. You can still fill the form by hand.</Alert>
      )}
      {photo && (
        <label className="flex min-h-11 items-start gap-2 text-sm" data-testid="ai-keep-photo">
          <input type="checkbox" className="mt-1 size-5" checked={keepPhoto} disabled={!a.source.attachable} onChange={(e) => setKeepPhoto(e.target.checked)} />
          <span>
            Keep this photo on the new entry
            <span className="block text-xs text-muted-foreground">
              {a.source.attachable ? "Saved as the edition's main photo, without location data. If you don't keep it, the server deletes it within about a day." : "This photo can no longer be kept."}
            </span>
          </span>
        </label>
      )}
      {error && <Alert variant="danger">{error}</Alert>}
      <div className="flex flex-wrap gap-2">
        {hasFields && (
          <Button
            type="button"
            disabled={busy}
            onClick={() =>
              onUse({
                candidate: c,
                analysis: a,
                accepted: fields.filter((f) => use[f]),
                values: Object.fromEntries(fields.filter((f) => SCALAR_FIELDS.includes(f) && use[f]).map((f) => [f, text[f] ?? ""])) as Partial<Record<NewEntryField, string>>,
                keepPhoto: photo && keepPhoto,
              })
            }
          >
            {useLabel}
          </Button>
        )}
        {!hasFields && photo && a.source.attachable && (
          <Button type="button" disabled={busy} onClick={() => onUse({ candidate: c, analysis: a, accepted: [], values: {}, keepPhoto })}>
            Continue with this photo
          </Button>
        )}
        <Button type="button" variant="outline" disabled={busy} onClick={() => void decline()}>
          {c ? "Decline suggestion" : "Close"}
        </Button>
        <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
          Continue manually
        </Button>
      </div>
    </div>
  );
}
