import { queryKeys } from "@/lib/api/query-keys";
import { useSubmission, type DuplicateMatch } from "@/features/library/submission";
import { tapLink } from "@/lib/utils";
import { useImperativeHandle, useReducer, useRef, useState, type FormEvent, type ReactNode, type RefObject } from "react";
import { Link } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleHelp, CopyPlus, PackageSearch, PackageX, Sparkles } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { api, ApiError, SubmissionKey, ok } from "@/lib/api/client";
import { useAuth } from "@/features/auth/auth";
import { METADATA_SOURCES } from "@/features/metadata/provider-errors";
import { intake, type IntakeCommitRequest, type IntakeCommitResponse, type MediaHint, type ResolveMatch, type ResolveResult } from "@/lib/api/intake";
import { useReferenceData } from "@/lib/reference";
import { WORK_TYPES } from "@/lib/labels";
import type { WorkType } from "@/lib/api/types";
import type { ScanResult } from "@/lib/scanner";
import { ErrorList, FormatsEditor } from "@/features/library/editors";
import { HoldingFields, scoped } from "@/features/library/holding-fields";
import { WarningList } from "@/features/library/identifiers-panel";
import { Attribution, ConfidenceBadge, candidateTitle } from "@/features/metadata/CandidateCard";
import { fieldLabel, formatValue, providerName } from "@/features/metadata/candidate-model";
import type { Candidate } from "@/lib/api/metadata";
import { candidateEditionText, candidateTitleText, initialChoices, levelNote, offeredFields, type CandidateChoices } from "./candidate-intake";
import { buildCommit, defaultsFrom, defaultWorkType, initialForm, type ConfirmForm, type Target } from "./intake-model";
import { AiAssist, AiPhotoButton, photoAllowed, type AiSource } from "@/features/ai/AiAssist";
import { PHOTO_GONE_CODES, aiSuggestedState } from "@/features/ai/ai-model";
import { AiResult } from "@/features/ai/AiReview";
import { useAiStatus } from "@/features/ai/useAiStatus";
import { getDefaults, setDefaults, type ScanOutcome } from "./session";

const DISC_SCHEMES = new Set(["UPC_A", "UPC_E", "EAN_13", "EAN_8", "GTIN_14"]);

/** A UPC/EAN that is not an ISBN, outside a book context: a retail package code (a disc). */
const isDisc = (result: ResolveResult | null, hint: MediaHint | null) => result !== null && DISC_SCHEMES.has(result.classification.scheme) && hint !== "BOOK";

/**
 * What to do after a disc scan finds nothing. "Find metadata" is on the title's (Work's) page, so
 * the saved disc's Recent entry links there ("Open title"). An admin whose TMDB cannot run is told
 * what to fix in Settings instead (others cannot read Settings, so they get the general advice).
 */
function DiscAdvice() {
  const { isAdmin } = useAuth();
  const q = useQuery({ queryKey: queryKeys.settings, queryFn: () => ok(api.GET("/api/v1/settings")), enabled: isAdmin, retry: false });
  const tmdb = q.data?.providers.find((p) => p.name === "tmdb");
  const settings = (
    <Link className={tapLink} to={METADATA_SOURCES}>
      Settings → Metadata sources
    </Link>
  );
  let next: ReactNode = " Then use Find metadata on the title's page: Open title under Recent takes you there.";
  if (tmdb && !tmdb.usable) {
    if (tmdb.read_only && !tmdb.enabled) next = " To fill in the title's details from TMDB, add tmdb to the server's PROVIDERS_ENABLED setting.";
    else if (!tmdb.credentials_configured) next = <> To fill in the title's details from TMDB, add a TMDB key in {settings}.</>;
    else next = <> To fill in the title's details from TMDB, switch TMDB on in {settings}.</>;
  }
  return (
    <p className="text-sm" data-testid="disc-barcode-note">
      Disc barcodes identify a retail package, not a title, so they never match a film or show on their own. Add it by hand: the barcode is saved with the new edition, so the next scan of this disc finds it.
      {next}
    </p>
  );
}

/** What the panel tells the scan page when the item is finished (the camera then resumes). */
export type Finished = ScanOutcome;

const releasePath = (m: ResolveMatch) => `/releases/${m.release_id}`;

/* ---------------------------------------------------------------- state cards */

const TONES = {
  owned: "border-l-emerald-600",
  known: "border-l-sky-600",
  possible: "border-l-amber-500",
  none: "border-l-slate-400",
} as const;

function StateCard({ tone, icon, title, testId, children }: { tone: keyof typeof TONES; icon: ReactNode; title: string; testId: string; children: ReactNode }) {
  return (
    <div className={`flex flex-col gap-3 rounded-md border border-l-4 bg-card p-3 ${TONES[tone]}`} data-testid={testId}>
      <h2 className="flex items-center gap-2 text-base font-semibold">
        {icon}
        {title}
      </h2>
      {children}
    </div>
  );
}

function SuggestionRow({ c, onUse }: { c: Candidate; onUse: () => void }) {
  const note = levelNote(c);
  const creators = formatValue(c.suggested["work.creators"]?.value);
  const year = formatValue(c.suggested["work.original_year"]?.value);
  return (
    <li className="flex flex-col gap-2 rounded-md border p-3" aria-label={`Suggestion ${candidateTitle(c)}`} data-testid="suggestion">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{candidateTitle(c)}</p>
        <ConfidenceBadge c={c} />
        <span className="text-xs text-muted-foreground">{providerName(c.provider)}</span>
      </div>
      {(creators || year) && <p className="text-sm text-muted-foreground">{[creators, year].filter(Boolean).join(" · ")}</p>}
      <p className="text-xs" data-testid={note.edition ? "edition-level" : "work-level-warning"}>
        {note.edition ? "Edition-level match." : "Title-level match only."} {note.text}
      </p>
      <Attribution c={c} />
      <Button type="button" className="self-start" onClick={onUse}>
        Use this suggestion
      </Button>
    </li>
  );
}

function ReleaseRow({ m, owned, onAdd }: { m: ResolveMatch; owned: boolean; onAdd: () => void }) {
  return (
    <li className="flex flex-col gap-2 rounded-md border p-2 sm:flex-row sm:items-center sm:justify-between" aria-label={`Release ${m.label}`}>
      <div className="text-sm">
        <p className="font-medium">{m.label}</p>
        <p className="text-muted-foreground">
          {m.owned_holding_count} owned{m.metadata_state !== "VERIFIED" ? " · details not verified" : ""}
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="button" onClick={onAdd}>
          {owned ? "Add another copy" : "Add this copy"}
        </Button>
        <Button asChild variant="outline">
          <Link to={releasePath(m)}>{owned ? "Edit existing" : "Open"}</Link>
        </Button>
      </div>
    </li>
  );
}

interface PanelProps {
  scan: ScanResult;
  hint: MediaHint | null;
  result: ResolveResult;
  onFinished: (f: Finished) => void;
  onRescan: () => void;
  dismissRef: RefObject<DismissConfirmation | null>;
}

/** Return true when the sheet can close without handling a pending submission. */
export type DismissConfirmation = () => boolean;

const actionsClass = "sticky bottom-0 z-10 flex flex-wrap gap-2 rounded-lg border bg-card p-2 shadow-xs";

type SuggestedState = "PROVISIONAL" | "NEEDS_VERIFICATION";

type Step =
  | { type: "choose" }
  | { type: "ai"; source: AiSource }
  | { type: "confirm"; target: Target; acceptInvalid: boolean; candidate?: Candidate; photoAnalysisId?: string | undefined; keepPhoto?: boolean; suggestedState?: SuggestedState };

/** The four match states plus the confirmation view. Nothing is saved until the user confirms. */
export function IntakePanel({ scan, hint, result, onFinished, onRescan, dismissRef }: PanelProps) {
  const [step, setStep] = useReducer((current: Step, next: Step) => current.type === "confirm" && next.type !== "choose" ? current : next, { type: "choose" });
  const aiStatus = useAiStatus();
  const releases = result.matches.filter((m) => m.kind === "RELEASE" && m.release_id);
  const works = result.matches.filter((m) => m.kind === "WORK");
  const tryInside = result.warnings.some((w) => w.code === "TRY_INSIDE_ISBN");
  const skip = () => onFinished({ outcome: "skipped", title: releases[0]?.label ?? works[0]?.label ?? null });

  if (step.type === "confirm") {
    return (
      <ConfirmAdd
        key={`${JSON.stringify(step.target)}|${step.candidate?.id ?? ""}`}
        target={step.target}
        candidate={step.candidate ?? null}
        photoAnalysisId={step.photoAnalysisId}
        keepPhotoByDefault={step.keepPhoto === true}
        suggestedState={step.suggestedState}
        scan={scan}
        hint={hint}
        result={result}
        acceptInvalid={step.acceptInvalid}
        onCancel={() => setStep({ type: "choose" })}
        onFinished={onFinished}
        dismissRef={dismissRef}
      />
    );
  }

  if (step.type === "ai") {
    const back = () => setStep({ type: "choose" });
    return (
      <div className="flex flex-col gap-3" data-testid="ai-scan">
        <h2 className="text-base font-semibold">{step.source.kind === "photo" ? "Ask AI about a photo" : "Describe it to AI"}</h2>
        <AiAssist
          source={step.source}
          workTypeHint={hint ?? undefined}
          onClose={back}
          renderResult={(a) => (
            <div className="flex flex-col gap-3">
              <AiResult analysis={a} />
              <div className="flex flex-wrap gap-2">
                {a.candidate && (
                  <Button
                    type="button"
                    onClick={() =>
                      setStep({
                        type: "confirm",
                        target: { kind: "new" },
                        acceptInvalid: false,
                        candidate: a.candidate!,
                        photoAnalysisId: a.source.kind === "UPLOAD" && a.source.attachable ? a.id : undefined,
                        suggestedState: aiSuggestedState(a),
                      })
                    }
                  >
                    Use this suggestion
                  </Button>
                )}
                {!a.candidate && a.source.kind === "UPLOAD" && a.source.attachable && (
                  <Button type="button" onClick={() => setStep({ type: "confirm", target: { kind: "new" }, acceptInvalid: false, photoAnalysisId: a.id, keepPhoto: true })}>
                    Add by hand and keep the photo
                  </Button>
                )}
                <Button type="button" variant="outline" onClick={back}>
                  Continue manually
                </Button>
              </div>
            </div>
          )}
        />
      </div>
    );
  }

  const confirm = (target: Target) => setStep({ type: "confirm", target, acceptInvalid: false });
  const otherWarnings = result.warnings.filter((w) => w.code !== "TRY_INSIDE_ISBN" && w.code !== "PROVIDERS_OFF");
  const providersOff = result.warnings.find((w) => w.code === "PROVIDERS_OFF");
  const providersOffline = (providersOff?.details as { reason?: string } | undefined)?.reason === "offline";
  // A retail package code (a disc), which no provider resolves to a title (spec §4.4).
  const discBarcode = isDisc(result, hint);

  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        Scanned code <code data-testid="scanned-code">{scan.raw_code}</code>
      </p>
      {tryInside && (
        <Alert variant="warning" data-testid="try-inside-isbn">
          <p className="font-medium">Scan the ISBN barcode inside the cover.</p>
          <p className="mt-1">This is the retail (UPC) barcode on a mass-market cover. The ISBN printed on the copyright page or inside the cover identifies the edition.</p>
          <Button type="button" className="mt-2" onClick={onRescan}>
            Rescan
          </Button>
        </Alert>
      )}
      <WarningList warnings={otherWarnings} />

      {result.match_status === "OWNED" && (
        <StateCard tone="owned" icon={<CheckCircle2 className="size-5 text-emerald-600" aria-hidden />} title="Already owned" testId="state-owned">
          <p className="text-sm">
            You already have {releases.reduce((n, m) => n + m.owned_holding_count, 0)} cop{releases.reduce((n, m) => n + m.owned_holding_count, 0) === 1 ? "y" : "ies"} of this code.
          </p>
          {releases.length > 1 && <p className="text-sm">More than one edition has this code. Choose the right one.</p>}
          <ul className="flex flex-col gap-2">
            {releases.map((m) => (
              <ReleaseRow key={m.release_id} m={m} owned onAdd={() => confirm({ kind: "release", releaseId: m.release_id!, label: m.label })} />
            ))}
          </ul>
        </StateCard>
      )}

      {result.match_status === "KNOWN_RELEASE" && (
        <StateCard tone="known" icon={<CopyPlus className="size-5 text-sky-600" aria-hidden />} title="Matching release" testId="state-known">
          <p className="text-sm">{releases.length > 1 ? "More than one edition has this code. Choose the right one." : "This code is a known edition that you do not own yet."}</p>
          <ul className="flex flex-col gap-2">
            {releases.map((m) => (
              <ReleaseRow key={m.release_id} m={m} owned={false} onAdd={() => confirm({ kind: "release", releaseId: m.release_id!, label: m.label })} />
            ))}
          </ul>
        </StateCard>
      )}

      {result.match_status === "CANDIDATES" && works.length > 0 && (
        <StateCard tone="possible" icon={<CircleHelp className="size-5 text-amber-500" aria-hidden />} title="Possible match" testId="state-possible">
          <p className="text-sm">This code is known for a title, but not for the edition you hold. Pick the title, then say which edition and format you have.</p>
          <ul className="flex flex-col gap-2">
            {works.map((m) =>
              m.work_ids.map((wid) => (
                <li key={wid} className="flex flex-col gap-2 rounded-md border p-2 sm:flex-row sm:items-center sm:justify-between" aria-label={`Title ${m.label}`}>
                  <p className="text-sm font-medium">{m.label}</p>
                  <div className="flex flex-wrap gap-2">
                    <Button type="button" onClick={() => confirm({ kind: "work", workId: wid, label: m.label })}>
                      Add my edition to this title
                    </Button>
                    <Button asChild variant="outline">
                      <Link to={`/works/${wid}`}>Open title</Link>
                    </Button>
                  </div>
                </li>
              )),
            )}
          </ul>
        </StateCard>
      )}

      {result.candidates.length > 0 && releases.length === 0 && (
        <StateCard tone="possible" icon={<PackageSearch className="size-5 text-amber-500" aria-hidden />} title="Suggestions from a metadata provider" testId="state-suggestions">
          <p className="text-sm text-muted-foreground">Nothing in your library has this code. Pick the closest suggestion to fill in the details, or create the item by hand. Nothing is saved until you confirm.</p>
          <ul className="flex flex-col gap-2">
            {result.candidates.map((c) => (
              <SuggestionRow key={c.id} c={c} onUse={() => setStep({ type: "confirm", target: { kind: "new" }, acceptInvalid: false, candidate: c })} />
            ))}
          </ul>
        </StateCard>
      )}

      {result.match_status === "NONE" && (
        <StateCard tone="none" icon={<PackageX className="size-5 text-slate-500" aria-hidden />} title="No match" testId="state-none">
          <p className="text-sm">Nothing in your library has this code. Add it by hand; the scanned code is attached to the new edition.</p>
          {providersOff && (
            <p className="text-sm" data-testid="providers-off">
              {providersOffline
                ? "Online lookups are paused (offline mode), so only your own library was checked. An admin can switch offline mode off to look up Open Library (books) and TMDB (films and TV)."
                : "Online lookups are off, so only your own library was checked. An admin can turn on Open Library (books) and TMDB (films and TV). "}
              {!providersOffline && <><br /><Link to={METADATA_SOURCES} className={tapLink}>Settings → Metadata sources</Link></>}
            </p>
          )}
          {discBarcode && <DiscAdvice />}
        </StateCard>
      )}

      <div className={actionsClass}>
        {result.match_status !== "NONE" && (
          <Button type="button" variant="outline" onClick={() => confirm({ kind: "new" })}>
            <PackageSearch className="size-4" aria-hidden /> Create manually
          </Button>
        )}
        {result.match_status === "NONE" && (
          <Button type="button" onClick={() => confirm({ kind: "new" })}>
            Create manually
          </Button>
        )}
        {aiStatus.usable && (
          <Button type="button" variant="outline" onClick={() => setStep({ type: "ai", source: { kind: "text" } })}>
            <Sparkles className="size-4" aria-hidden /> Describe it
          </Button>
        )}
        {photoAllowed(aiStatus.status) && <AiPhotoButton onFile={(file) => setStep({ type: "ai", source: { kind: "photo", file } })} />}
        <Button type="button" variant="outline" onClick={skip}>
          Skip
        </Button>
      </div>
    </div>
  );
}

/* --------------------------------------------------------------- invalid code */

export function InvalidCodePanel({
  scan,
  hint,
  message,
  expected,
  onFinished,
  onRescan,
  dismissRef,
  replacement,
}: {
  replacement: ReactNode;
  scan: ScanResult;
  hint: MediaHint | null;
  message: string;
  expected: string | null;
  onFinished: (f: Finished) => void;
  onRescan: () => void;
  dismissRef: RefObject<DismissConfirmation | null>;
}) {
  type InvalidView = { kind: "invalid" } | { kind: "confirm" };
  const [view, show] = useReducer((_: InvalidView, next: InvalidView) => next, { kind: "invalid" });
  if (view.kind === "confirm") {
    return (
      <ConfirmAdd
        target={{ kind: "new" }}
        scan={scan}
        hint={hint}
        result={null}
        acceptInvalid
        onCancel={() => show({ kind: "invalid" })}
        onFinished={onFinished}
        dismissRef={dismissRef}
      />
    );
  }
  return (
    <div className="flex flex-col gap-3" data-testid="state-invalid">
      <Alert variant="danger">
        <p className="font-medium">This code cannot be verified.</p>
        <p className="mt-1">
          {/* A wrong check digit: the fix depends on how the code came in (the server's text is written for agents). */}
          {expected === null
            ? message
            : scan.source === "typed"
              ? "The check digit is wrong. Check the number you typed against the one printed under the barcode."
              : "The check digit is wrong, so the barcode was probably misread. Rescan it, or type the number printed under it."}
        </p>
        {expected && (
          <p className="mt-1">
            Expected check digit: <strong data-testid="expected-check-digit">{expected}</strong>
          </p>
        )}
      </Alert>
      <p className="text-sm text-muted-foreground">
        Scanned code <code>{scan.raw_code}</code>
      </p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" onClick={onRescan}>
          Rescan
        </Button>
        {expected && (
          <Button type="button" variant="outline" onClick={() => show({ kind: "confirm" })}>
            Keep as unverified code
          </Button>
        )}
        <Button type="button" variant="outline" onClick={() => onFinished({ outcome: "skipped", title: null })}>
          Skip
        </Button>
      </div>
      {replacement}
    </div>
  );
}

/* ------------------------------------------------------------ confirmation view */

/** What the provider suggested, one editable row per field. Unticked rows are not used; an edited row becomes the user's own value. */
function CandidateSection({ c, choices, onChoices, errors }: { c: Candidate; choices: CandidateChoices; onChoices: (v: CandidateChoices) => void; errors: Record<string, string> }) {
  const note = levelNote(c);
  const fields = offeredFields(c);
  return (
    <fieldset className="flex flex-col gap-2 rounded-md border bg-muted p-3" data-testid="candidate-section">
      <legend className="px-1 text-sm font-medium">
        Details from {providerName(c.provider)} for “{candidateTitle(c)}”
      </legend>
      <p className={note.edition ? "text-xs" : "text-sm font-medium"} data-testid={note.edition ? "edition-level" : "work-level-warning"}>
        {note.text}
      </p>
      <Attribution c={c} />
      {fields.length === 0 && <p className="text-sm text-muted-foreground">Only the title is used from this suggestion.</p>}
      {fields.map((f) => {
        const readOnly = f === "work.creators" || f === "release.identifiers";
        return (
          <div key={f} className="flex items-start gap-2" data-field={f}>
            <label className="flex min-h-11 min-w-11 shrink-0 items-center justify-center">
              <input
                type="checkbox"
                className="size-5"
                checked={choices.use[f] ?? false}
                aria-label={`Use ${fieldLabel(f).toLowerCase()} from provider`}
                onChange={(e) => onChoices({ ...choices, use: { ...choices.use, [f]: e.target.checked } })}
              />
            </label>
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <span className="text-sm font-medium">{fieldLabel(f)}</span>
              {readOnly ? (
                <p className="break-words text-sm">{formatValue(c.suggested[f]!.value)}</p>
              ) : (
                <Input
                  aria-label={fieldLabel(f)}
                  value={choices.text[f] ?? ""}
                  disabled={!choices.use[f]}
                  autoComplete="off"
                  aria-invalid={errors[f] ? true : undefined}
                  onChange={(e) => onChoices({ ...choices, text: { ...choices.text, [f]: e.target.value } })}
                />
              )}
              {errors[f] && <p className="text-sm text-danger">{errors[f]}</p>}
            </div>
          </div>
        );
      })}
    </fieldset>
  );
}

function ConfirmAdd({
  target,
  candidate: initialCandidate = null,
  photoAnalysisId,
  keepPhotoByDefault = false,
  suggestedState,
  scan,
  hint,
  result,
  acceptInvalid,
  onCancel,
  onFinished,
  dismissRef,
}: {
  target: Target;
  candidate?: Candidate | null;
  /** An AI analysis of a photo sent with the request; its photo can be kept on the new entry (I21). */
  photoAnalysisId?: string | undefined;
  /** Start with "keep the photo" ticked: only the button that says "keep the photo" opts in. */
  keepPhotoByDefault?: boolean;
  /** The state the AI analysis suggested: the new Work and Release are saved with it while its suggestion is in use. */
  suggestedState?: SuggestedState | undefined;
  scan: ScanResult;
  hint: MediaHint | null;
  result: ResolveResult | null;
  acceptInvalid: boolean;
  onCancel: () => void;
  onFinished: (f: Finished) => void;
  dismissRef: RefObject<DismissConfirmation | null>;
}) {
  const qc = useQueryClient();
  const ref = useReferenceData();
  // The suggestion in use; dropped (and the add continues by hand) if the server says it is no longer open.
  const [candidate, setCandidate] = useState<Candidate | null>(initialCandidate);
  const [choices, setChoices] = useState<CandidateChoices>(() => (initialCandidate ? initialChoices(initialCandidate) : { use: {}, text: {} }));
  const [form, setForm] = useState<ConfirmForm>(() => {
    const f = initialForm(defaultWorkType(hint, result), getDefaults());
    return initialCandidate ? { ...f, title: candidateTitleText(initialCandidate), edition: candidateEditionText(initialCandidate) } : f;
  });
  const { state: submission, dispatch, edit, invalid, busy, errors, formErrors, duplicates } =
    useSubmission<void, { body: IntakeCommitRequest; key: string }>();
  const networkFailure = submission.status === "network_error" ? submission.retry : null;
  const keys = useRef(new SubmissionKey());
  const [keepPhoto, setKeepPhoto] = useState(keepPhotoByDefault);

  function saveForLater() {
    if (!networkFailure) return;
    onFinished({
      outcome: "pending",
      title: form.title.trim() || (target.kind !== "new" ? target.label : null),
      detail: "No response from the server. Retry to confirm it was saved.",
      retry: networkFailure,
    });
  }

  useImperativeHandle(dismissRef, () => () => {
    if (busy) return false;
    if (!networkFailure) return true;
    saveForLater();
    return false;
  });

  const newRelease = target.kind !== "release";

  async function submit(opts: { acknowledge?: boolean; target?: Target } = {}) {
    const t = opts.target ?? target;
    const built = buildCommit({ target: t, scan, hint, form, acceptInvalid, acknowledge: opts.acknowledge === true, candidate: t.kind === "new" ? candidate : null, choices, ...(candidate && suggestedState && { state: suggestedState }) });
    if (photoAnalysisId && keepPhoto && t.kind !== "release") built.body = { ...built.body, attach_analysis_image: photoAnalysisId };
    if (busy) return;
    if (Object.keys(built.errors).length) return invalid(built.errors);
    const idem = keys.current.for(built.body);
    dispatch({ status: "submitting" });
    try {
      const res: IntakeCommitResponse = await intake.commit(built.body, idem);
      keys.current.reset();
      setDefaults(defaultsFrom(form, t.kind !== "release", getDefaults()));
      void qc.invalidateQueries({ queryKey: queryKeys.library.all });
      void qc.invalidateQueries({ queryKey: queryKeys.work.all });
      void qc.invalidateQueries({ queryKey: queryKeys.release.all });
      const title = res.work?.title ?? (t.kind === "new" ? form.title.trim() : t.label);
      dispatch({ status: "submitted", result: undefined });
      onFinished({
        outcome: res.created.release ? "added" : "copy",
        title: title || scan.raw_code,
        link: `/releases/${res.release.id}`,
        // A disc's details come from "Find metadata", which is on the title's page.
        ...(res.work && isDisc(result, hint) && { titleLink: `/works/${res.work.id}` }),
      });
    } catch (err) {
      if (!(err instanceof ApiError)) {
        dispatch({ status: "network_error", retry: { body: built.body, key: idem["Idempotency-Key"] } });
        return;
      }
      if (err.code === "POSSIBLE_DUPLICATE") {
        dispatch({ status: "duplicate_warning", matches: Array.isArray(err.details["matches"]) ? (err.details["matches"] as DuplicateMatch[]) : [] });
      } else if (keepPhoto && err.fieldIssues.some((i) => (PHOTO_GONE_CODES as readonly string[]).includes(i.code))) {
        setKeepPhoto(false);
        invalid({}, ["The photo from the AI analysis can no longer be kept. Nothing was saved. Save again without it, then add a photo on the edition's page."]);
      } else if (err.code === "CANDIDATE_NOT_OPEN" && candidate) {
        setCandidate(null);
        invalid({}, ["That suggestion was already used or has expired. Nothing was saved. Check the details and save again to add it by hand."]);
      } else if (err.code === "VALIDATION_FAILED") {
        const map = issuesToMap(err.fieldIssues);
        invalid(map, err.fieldIssues.length ? [] : [err.message]);
      } else {
        invalid({}, [err.hint ? `${err.message} ${err.hint}` : err.message]);
      }
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void submit();
  }

  const heading =
    target.kind === "release" ? `Add a copy of ${target.label}` : target.kind === "work" ? `New edition of ${target.label}` : "Create manually";
  const holdingErrors = scoped(errors, "holding");

  return (
    <form onChangeCapture={edit} onSubmit={onSubmit} noValidate className="flex flex-col gap-4" aria-label="Confirm add" data-testid="confirm-add">
      <fieldset disabled={busy} className="contents">
      <h2 className="text-base font-semibold">{heading}</h2>
      <p className="text-sm text-muted-foreground">
        Scanned code <code>{scan.raw_code}</code>
        {acceptInvalid && " (kept as an unverified code)"}
      </p>
      {candidate && target.kind === "new" && <CandidateSection c={candidate} choices={choices} onChoices={setChoices} errors={errors} />}
      {photoAnalysisId && target.kind !== "release" && (
        <label className="flex min-h-11 items-center gap-2 text-sm" data-testid="ai-keep-photo">
          <input type="checkbox" className="size-5" checked={keepPhoto} onChange={(e) => setKeepPhoto(e.target.checked)} />
          <span>
            Keep this photo on the new entry
            <span className="block text-xs text-muted-foreground">If you don't keep it, the server deletes it within about a day.</span>
          </span>
        </label>
      )}
      {formErrors.length > 0 && (
        <Alert variant="danger">
          <ul className="list-inside list-disc">
            {formErrors.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </Alert>
      )}
      {duplicates && (
        <Alert variant="warning" data-testid="possible-duplicate">
          <p className="font-medium">This code is already on another edition in the library.</p>
          <ul className="mt-1 flex flex-col gap-2">
            {duplicates.map((d) => (
              <li key={d.release_id} className="flex flex-wrap items-center gap-2">
                <Link className={tapLink} to={`/releases/${d.release_id}`}>
                  Open the existing edition
                </Link>
                {d.owned_count != null ? <span>({d.owned_count} owned)</span> : null}
                <Button type="button" size="sm" disabled={busy} onClick={() => void submit({ target: { kind: "release", releaseId: d.release_id, label: "the existing edition" } })}>
                  Add a copy to it instead
                </Button>
              </li>
            ))}
          </ul>
          <Button type="button" className="mt-2" variant="outline" size="sm" disabled={busy} onClick={() => void submit({ acknowledge: true })}>
            It&apos;s a different edition
          </Button>
        </Alert>
      )}

      {target.kind === "new" && (
        <>
          <Field label="Type" error={errors["work.type"]}>
            {(p) => (
              <Select {...p} value={form.type} onChange={(e) => setForm({ ...form, type: e.target.value as WorkType })}>
                {WORK_TYPES.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Title" error={errors["work.title"]}>
            {(p) => <Input {...p} value={form.title} autoComplete="off" onChange={(e) => setForm({ ...form, title: e.target.value })} />}
          </Field>
        </>
      )}
      {newRelease && (
        <>
          <Field label="Edition name" error={errors["release.edition_name"]} hint="Optional, for example “Collector's box”.">
            {(p) => <Input {...p} value={form.edition} autoComplete="off" onChange={(e) => setForm({ ...form, edition: e.target.value })} />}
          </Field>
          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium">Formats</p>
            <FormatsEditor rows={form.formats} onChange={(formats) => { edit(); setForm({ ...form, formats }); }} formats={ref.data?.media_formats ?? []} />
            <ErrorList errors={errors} prefix="release.formats" />
          </div>
        </>
      )}
      <HoldingFields compact value={form.holding} onChange={(holding) => setForm({ ...form, holding })} errors={holdingErrors} />
      <div className={actionsClass}>
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Add this copy"}
        </Button>
        {networkFailure ? (
          <Button type="button" variant="outline" onClick={saveForLater}>Save for later</Button>
        ) : (
          <>
            <Button type="button" variant="outline" onClick={onCancel} disabled={busy}>Back</Button>
            <Button type="button" variant="outline" disabled={busy} onClick={() => onFinished({ outcome: "skipped", title: form.title.trim() || null })}>
              Skip
            </Button>
          </>
        )}
      </div>
      </fieldset>
    </form>
  );
}
