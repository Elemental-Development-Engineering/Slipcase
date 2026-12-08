import { queryKeys } from "@/lib/api/query-keys";
import { useSubmission, type DuplicateMatch } from "@/features/library/submission";
import { cn, tapLink } from "@/lib/utils";
import { useEffect, useId, useReducer, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router";
import { useUrlParams } from "@/lib/url-params";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Plus, Sparkles, Trash2 } from "lucide-react";
import { ApiError, SubmissionKey } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { CatalogEntryRequest, CatalogEntryResponse, IdentifierInput, InputScheme, MetadataState, WorkType } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { useReferenceData } from "@/lib/reference";
import { BARCODE_INPUT_SCHEMES, INPUT_SCHEME_LABELS, RELEASE_INPUT_SCHEMES, WORK_TYPES } from "@/lib/labels";
import { YEAR_ERROR, parseYear } from "./edit-support";
import { CoverageEditor, CreatorsEditor, ErrorList, FormatsEditor, SeriesEditor, coverageToInput, creatorsToInput, emptyCoverage, formatsToInput, seriesToInput, type CoverageState, type CreatorRow, type FormatRow, type SeriesRow } from "./editors";
import { HoldingFields, emptyHoldingForm, holdingCreateFields, scoped, type HoldingForm } from "./holding-fields";
import { WarningList } from "./identifiers-panel";
import { MetadataStateSelect } from "./form-bits";
import { AiAssist, AiPhotoButton, photoAllowed, type AiSource } from "@/features/ai/AiAssist";
import { AiBadge, AiNewEntryReview } from "@/features/ai/AiReview";
import { PHOTO_GONE_CODES, UNUSABLE_REASONS, confirmedFields, aiSuggestedState, photoToKeep, suggestedCreatorRows, type NewEntryChoice } from "@/features/ai/ai-model";
import { useAiStatus } from "@/features/ai/useAiStatus";
import { formatValue } from "@/features/metadata/candidate-model";

export function strOrUndef(s: string): string | undefined {
  const t = s.trim();
  return t === "" ? undefined : t;
}

interface IdentifierRow {
  scheme: InputScheme;
  value: string;
  accept_invalid: boolean;
}



function IdentifierRows({ rows, onChange, errors }: { rows: IdentifierRow[]; onChange: (r: IdentifierRow[]) => void; errors: Record<string, string> }) {
  const set = (i: number, p: Partial<IdentifierRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  return (
    <div className="flex flex-col gap-2">
      {rows.map((r, i) => {
        const err = errors[`release.identifiers.${i}.value`];
        return (
          <div key={i} className="flex flex-col gap-1">
            <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)_auto]">
              <Select aria-label={`Identifier ${i + 1} kind`} value={r.scheme} onChange={(e) => set(i, { scheme: e.target.value as InputScheme, accept_invalid: false })}>
                {RELEASE_INPUT_SCHEMES.map((s) => (
                  <option key={s} value={s}>
                    {INPUT_SCHEME_LABELS[s]}
                  </option>
                ))}
              </Select>
              <Input
                className="col-span-2 sm:col-span-1 sm:col-start-2 sm:row-start-1"
                aria-label={`Identifier ${i + 1} code`}
                aria-invalid={err ? true : undefined}
                autoComplete="off"
                inputMode={BARCODE_INPUT_SCHEMES.has(r.scheme) ? "numeric" : "text"}
                value={r.value}
                onChange={(e) => set(i, { value: e.target.value, accept_invalid: false })}
              />
              <Button type="button" variant="ghost" size="sm" className="col-start-2 row-start-1 sm:col-start-3" aria-label={`Remove identifier ${i + 1}`} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
                <Trash2 className="size-4" aria-hidden />
              </Button>
            </div>
            {err && <p className="text-sm text-danger">{err}</p>}
            {err && BARCODE_INPUT_SCHEMES.has(r.scheme) && (
              <label className="flex min-h-11 items-center gap-2 text-sm">
                <input type="checkbox" className="size-5" checked={r.accept_invalid} onChange={(e) => set(i, { accept_invalid: e.target.checked })} />
                Keep this code as typed even though its check digit is wrong
              </label>
            )}
          </div>
        );
      })}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => onChange([...rows, { scheme: "ISBN_13", value: "", accept_invalid: false }])}>
        <Plus className="size-4" aria-hidden /> Add barcode or ID
      </Button>
    </div>
  );
}

/** The form fields an AI draft can fill in. */
interface AiFields {
  title: string;
  releaseYear: string;
  edition: string;
  type: WorkType;
  creators: CreatorRow[];
  formats: FormatRow[];
  state: MetadataState;
}

const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

const QUICK_FORMATS: Record<WorkType, readonly string[]> = {
  BOOK: ["HARDCOVER", "PAPERBACK", "EBOOK", "AUDIOBOOK"],
  FILM: ["DVD", "BLU_RAY", "UHD_4K_BLURAY", "DIGITAL_VIDEO_LICENSE"],
  TV_SERIES: ["DVD", "BLU_RAY", "DIGITAL_VIDEO_FILE", "DIGITAL_VIDEO_LICENSE"],
};

const OPTIONAL_FIELDS = {
  edition: [
    "work.original_year", "work.series", "release.display_name", "release.edition_name",
    "release.publisher_or_studio", "release.release_year", "release.metadata_state",
    "release.season_coverage", "release.all_seasons_known",
  ],
  identifiers: ["release.identifiers"],
  holding: ["holding.owner_person_id", "holding.acquired_on", "holding.purchase_amount_minor", "holding.currency_code", "holding.notes"],
} as const;

type AddSectionName = keyof typeof OPTIONAL_FIELDS;
type AddSectionState = { kind: "collapsed" } | { kind: "expanded" };
type AddSections = Record<AddSectionName, AddSectionState>;
type AddSectionsAction =
  | { type: "toggle"; section: AddSectionName }
  | { type: "open"; sections: AddSectionName[] }
  | { type: "reset"; showEdition: boolean };

function initialSections(showEdition: boolean): AddSections {
  return {
    edition: { kind: showEdition ? "expanded" : "collapsed" },
    identifiers: { kind: "collapsed" },
    holding: { kind: "collapsed" },
  };
}

function addSectionsReducer(state: AddSections, action: AddSectionsAction): AddSections {
  switch (action.type) {
    case "toggle":
      return { ...state, [action.section]: { kind: state[action.section].kind === "expanded" ? "collapsed" : "expanded" } };
    case "open": {
      const next = { ...state };
      for (const section of action.sections) next[section] = { kind: "expanded" };
      return next;
    }
    case "reset":
      return initialSections(action.showEdition);
  }
}

function OptionalSection({ title, state, summary, onToggle, children }: {
  title: string;
  state: AddSectionState;
  summary?: string;
  onToggle: () => void;
  children: ReactNode;
}) {
  const id = useId();
  const expanded = state.kind === "expanded";
  return (
    <section className="min-w-0 rounded-xl border bg-card">
      <h2>
        <button
          type="button"
          className="flex min-h-11 w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-left text-sm sm:px-4"
          aria-controls={id}
          aria-expanded={expanded}
          onClick={onToggle}
        >
          <span className="min-w-0">
            <span className="block font-semibold">{title}</span>
            {!expanded && summary && <span className="block truncate text-xs text-muted-foreground">{summary}</span>}
          </span>
          <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground", expanded && "rotate-180")} aria-hidden />
        </button>
      </h2>
      <div id={id} hidden={!expanded} className="min-w-0">
        {expanded && <div className="flex min-w-0 flex-col gap-3 border-t p-3 sm:p-4">{children}</div>}
      </div>
    </section>
  );
}

type AddAiPanel = { kind: "closed" } | { kind: "assist"; source: AiSource };

export function AddPage() {
  const qc = useQueryClient();
  const [search] = useUrlParams();
  const existingWorkId = search.get("work");
  const existing = useQuery({ queryKey: queryKeys.work.detail(existingWorkId), enabled: !!existingWorkId, queryFn: () => m2.getWork(existingWorkId!), retry: false });
  const ref = useReferenceData();

  const [type, setTypeValue] = useState<WorkType>("BOOK");
  const [title, setTitle] = useState("");
  const [year, setYear] = useState("");
  const [creators, setCreators] = useState<CreatorRow[]>([]);
  const [series, setSeries] = useState<SeriesRow[]>([]);
  const [name, setName] = useState("");
  const [edition, setEdition] = useState("");
  const [publisher, setPublisher] = useState("");
  const [releaseYear, setReleaseYear] = useState("");
  const [state, setState] = useState<MetadataState>("PROVISIONAL");
  const [formats, setFormats] = useState<FormatRow[]>([]);
  const [identifiers, setIdentifiers] = useState<IdentifierRow[]>([]);
  const [coverage, setCoverage] = useState<CoverageState>(emptyCoverage);
  const [owned, setOwned] = useState(true);
  const [holding, setHolding] = useState<HoldingForm>(emptyHoldingForm);
  const aiStatus = useAiStatus();
  const [aiPanelState, showAi] = useReducer((_: AddAiPanel, next: AddAiPanel) => next, { kind: "closed" });
  const closeAi = () => showAi({ kind: "closed" });
  const [sections, dispatchSections] = useReducer(addSectionsReducer, existingWorkId !== null, initialSections);
  useEffect(() => {
    if (existingWorkId) dispatchSections({ type: "open", sections: ["edition"] });
  }, [existingWorkId]);

  function setType(value: WorkType) {
    setTypeValue(value);
    if (value === "TV_SERIES") dispatchSections({ type: "open", sections: ["edition"] });
  }
  /** The AI suggestion the form was prefilled from; its unchanged fields are committed as confirmed. */
  const [aiDraft, setAiDraft] = useState<NewEntryChoice | null>(null);
  /**
   * What applying AI drafts overwrote. `before` holds each field as the person had it before the
   * first draft touched it; `applied` holds the AI value last written. Discarding restores a field
   * only while it still equals `applied`: a field the person edited afterwards is theirs and stays.
   */
  const aiUndo = useRef<{ before: Partial<AiFields>; applied: Partial<AiFields> } | null>(null);

  const formRef = useRef<HTMLFormElement>(null);
  const { state: submission, dispatch, edit, invalid: showErrors, busy, errors, formErrors, duplicates } = useSubmission<CatalogEntryResponse>();
  const result = submission.status === "submitted" ? submission.result : null;
  useEffect(() => {
    if (Object.keys(errors).length) formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [errors]);
  const keys = useRef(new SubmissionKey());

  const workType: WorkType = existingWorkId ? (existing.data?.type ?? "BOOK") : type;

  function invalid(fields: Record<string, string>, messages?: string[]) {
    const names = Object.keys(OPTIONAL_FIELDS) as AddSectionName[];
    const keys = Object.keys(fields);
    const affected = names.filter((section) => OPTIONAL_FIELDS[section].some(
      (prefix) => keys.some((key) => key === prefix || key.startsWith(`${prefix}.`)),
    ));
    if (affected.length) dispatchSections({ type: "open", sections: affected });
    showErrors(fields, messages);
  }

  async function submit(acknowledge: boolean) {
    if (busy) return;
    const y = parseYear(year);
    const ry = parseYear(releaseYear);
    const clientErrs: Record<string, string> = {
      ...(!existingWorkId && y.kind === "invalid" && { "work.original_year": YEAR_ERROR }),
      ...(ry.kind === "invalid" && { "release.release_year": YEAR_ERROR }),
    };
    const hold = owned ? holdingCreateFields(holding) : null;
    if (hold) for (const [k, v] of Object.entries(hold.errors)) clientErrs[`holding.${k}`] = v;
    if (Object.keys(clientErrs).length) return invalid(clientErrs);

    const ids: IdentifierInput[] = identifiers
      .filter((r) => r.value.trim() !== "")
      .map((r) => ({ scheme: r.scheme, value: r.value.trim(), source: "MANUAL_ENTRY" as const, accept_invalid: r.accept_invalid === true }));
    const cov = workType === "TV_SERIES" ? coverageToInput(coverage.rows) : [];
    const confirmed = aiDraft?.candidate ? confirmedFields(aiDraft.candidate, aiDraft.accepted, { "work.title": title, "release.release_year": releaseYear, "release.edition_name": edition }, creators) : [];
    // Creators still as the AI wrote them are filled in by the server from the candidate, so none are sent beside them.
    // Once the person changes any row, the editor's full list is their own value and is sent instead.
    const aiCreators = confirmed.includes("work.creators");

    dispatch({ status: "submitting" });
    try {
      const body: CatalogEntryRequest = {
        acknowledge_duplicates: acknowledge,
        work: existingWorkId
          ? { mode: "existing", work_id: existingWorkId }
          : {
              mode: "new",
              // An AI draft sets the state the review screen announced (Provisional or Needs verification).
              metadata_state: aiDraft?.candidate ? aiSuggestedState(aiDraft.analysis) : "PROVISIONAL",
              type,
              title: title.trim(),
              ...(y.kind === "ok" && { original_year: y.value }),
              ...(!aiCreators && creators.length > 0 && { creators: creatorsToInput(creators) }),
              ...(seriesToInput(series).length > 0 && { series: seriesToInput(series) }),
            },
        release: {
          mode: "new",
          content_role: "MAIN",
          metadata_state: state,
          ...(strOrUndef(name) && { display_name: name.trim() }),
          ...(strOrUndef(edition) && { edition_name: edition.trim() }),
          ...(strOrUndef(publisher) && { publisher_or_studio: publisher.trim() }),
          ...(ry.kind === "ok" && { release_year: ry.value }),
          ...(formats.length > 0 && { formats: formatsToInput(formats) }),
          ...(ids.length > 0 && { identifiers: ids }),
          ...(workType === "TV_SERIES" && cov.length > 0 && { season_coverage: cov, all_seasons_known: coverage.all_seasons_known }),
        },
        ...(hold && { holding: hold.fields }),
        ...(aiDraft?.candidate && confirmed.length > 0 && { candidate_id: aiDraft.candidate.id, confirmed_fields: confirmed }),
        ...(photoToKeep(aiDraft) && { attach_analysis_image: photoToKeep(aiDraft) }),
      };
      const res = await m2.createEntry(body, keys.current.for(body));
      keys.current.reset();
      dispatch({ status: "submitted", result: res });
      void qc.invalidateQueries({ queryKey: queryKeys.library.all });
      void qc.invalidateQueries({ queryKey: queryKeys.work.all });
    } catch (err) {
      if (!(err instanceof ApiError)) {
        dispatch({ status: "network_error", retry: undefined });
        return;
      }
      if (err.code === "ai_candidate_not_verifiable" || err.fieldIssues.some((i) => i.code === "ai_candidate_not_verifiable")) {
        dispatchSections({ type: "open", sections: ["edition"] });
        invalid({}, ["An AI suggestion alone cannot make an entry Verified. Choose “Provisional” or “Needs verification” under “How well known”, or discard the AI suggestion. You can verify it later by editing. Nothing was saved."]);
      } else if (aiDraft?.keepPhoto && err.fieldIssues.some((i) => (PHOTO_GONE_CODES as readonly string[]).includes(i.code))) {
        setAiDraft({ ...aiDraft, keepPhoto: false });
        invalid({}, ["The photo from the AI analysis can no longer be kept (it was already used or has been deleted). Nothing was saved. Save again without it, then add a photo on the edition's page."]);
      } else if (err.code === "CANDIDATE_NOT_OPEN" && aiDraft) {
        aiUndo.current = null;
        setAiDraft(null);
        invalid({}, ["The AI suggestion was already used or has expired. Nothing was saved. Check the details and save again to add them by hand."]);
      } else if (err.code === "POSSIBLE_DUPLICATE") {
        // 409: nothing was created. The user decides; we never merge silently.
        dispatch({ status: "duplicate_warning", matches: Array.isArray(err.details["matches"]) ? (err.details["matches"] as DuplicateMatch[]) : [] });
      } else if (err.code === "INVALID_IDENTIFIER") {
        const loc = Array.isArray(err.details["loc"]) ? (err.details["loc"] as (string | number)[]) : [];
        const at = loc.slice(1).join(".");
        if (at.startsWith("release.identifiers.")) invalid({ [at]: err.message });
        else invalid({}, [err.message]);
      } else if (err.code === "VALIDATION_FAILED") {
        const map = issuesToMap(err.fieldIssues);
        const known = new Set(["work.type", "work.title", "work.original_year", "release.display_name", "release.edition_name", "release.publisher_or_studio", "release.release_year", "release.metadata_state"]);
        const prefixes = ["holding.", "release.formats", "release.identifiers", "release.season_coverage", "release.all_seasons_known", "work.creators", "work.series"];
        const loose = err.fieldIssues.filter((i) => !known.has(i.field) && !prefixes.some((p) => i.field.startsWith(p)));
        invalid(map, loose.length ? loose.map((i) => i.message) : err.fieldIssues.length ? [] : [err.message]);
      } else {
        invalid({}, [err.hint ? `${err.message} ${err.hint}` : err.message]);
      }
    }
  }

  function reset() {
    edit();
    setTitle("");
    setYear("");
    setCreators([]);
    setSeries([]);
    setName("");
    setEdition("");
    setPublisher("");
    setReleaseYear("");
    setState("PROVISIONAL");
    setFormats([]);
    setIdentifiers([]);
    setCoverage(emptyCoverage);
    setHolding(emptyHoldingForm);
    setOwned(true);
    setAiDraft(null);
    aiUndo.current = null;
    closeAi();
    dispatchSections({ type: "reset", showEdition: Boolean(existingWorkId) || workType === "TV_SERIES" });
  }

  function useAiChoice(c: NewEntryChoice) {
    edit();
    const v = c.values;
    const current: AiFields = { title, releaseYear, edition, type, creators, formats, state };
    const undo = aiUndo.current ?? { before: {}, applied: {} };
    const write = <K extends keyof AiFields>(key: K, value: AiFields[K], set: (v: AiFields[K]) => void) => {
      // First touch, or the person edited the field since the last AI write: their value is the one to restore.
      if (!(key in undo.before) || !sameValue(current[key], undo.applied[key])) undo.before[key] = current[key];
      undo.applied[key] = value;
      set(value);
    };
    if (c.accepted.includes("work.title") && v["work.title"] !== undefined) write("title", v["work.title"], setTitle);
    if (c.accepted.includes("release.release_year") && v["release.release_year"] !== undefined) write("releaseYear", v["release.release_year"], setReleaseYear);
    if (c.accepted.includes("release.edition_name") && v["release.edition_name"] !== undefined) write("edition", v["release.edition_name"], setEdition);
    const x = c.analysis.extraction;
    if (x?.type && WORK_TYPES.some((t) => t.value === x.type!.value)) write("type", x.type.value as WorkType, setType);
    // Rows the person already typed stay unless they accepted the AI creators.
    if (c.candidate && c.accepted.includes("work.creators")) write("creators", suggestedCreatorRows(c.candidate), setCreators);
    if (formats.length === 0 && x?.formats && x.formats.length > 0) write("formats", x.formats.map((f) => ({ code: f.code, quantity: "", description: "", technical_notes: "" })), setFormats);
    if (c.candidate) write("state", aiSuggestedState(c.analysis), setState);
    aiUndo.current = undo;
    setAiDraft(c);
    const opened: AddSectionName[] = [];
    if (undo.applied.releaseYear !== undefined || undo.applied.edition !== undefined || c.candidate) opened.push("edition");
    if (c.accepted.includes("release.identifiers")) opened.push("identifiers");
    if (opened.length) dispatchSections({ type: "open", sections: opened });
    closeAi();
  }

  /** Drop the suggestion and take the AI's values back out of the form, leaving anything the person changed since. */
  function discardAiDraft() {
    edit();
    const undo = aiUndo.current;
    aiUndo.current = null;
    setAiDraft(null);
    if (!undo) return;
    const back = <K extends keyof AiFields>(key: K, current: AiFields[K], set: (v: AiFields[K]) => void) => {
      if (key in undo.before && sameValue(current, undo.applied[key])) set(undo.before[key] as AiFields[K]);
    };
    back("title", title, setTitle);
    back("releaseYear", releaseYear, setReleaseYear);
    back("edition", edition, setEdition);
    back("type", type, setType);
    back("creators", creators, setCreators);
    back("formats", formats, setFormats);
    back("state", state, setState);
  }

  if (result) {
    const workId = result.work?.id;
    return (
      <section className="flex max-w-xl flex-col gap-4">
        <h1 className="font-serif text-2xl">Added</h1>
        <Alert>
          <p>
            {result.work ? <strong>{result.work.title}</strong> : "Release"} was saved
            {result.holding ? " with one copy." : "."}
          </p>
          {result.attached_image_id && <p data-testid="photo-kept">Your photo was kept as the edition&apos;s main photo.</p>}
        </Alert>
        <WarningList warnings={result.warnings} />
        <div className="flex flex-col gap-2 sm:flex-row">
          {workId && (
            <Button asChild>
              <Link to={`/works/${workId}`}>Open it</Link>
            </Button>
          )}
          <Button asChild variant="outline">
            <Link to={`/releases/${result.release.id}`}>Open the edition</Link>
          </Button>
          <Button variant="outline" onClick={reset}>
            Add another
          </Button>
        </div>
      </section>
    );
  }

  const holdingErrors = scoped(errors, "holding");
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submit(false);
  };

  const availableFormats = ref.data?.media_formats ?? [];
  const quickFormats = QUICK_FORMATS[workType].flatMap((code) => availableFormats.filter((format) => format.code === code));
  const updateFormats = (value: FormatRow[]) => { edit(); setFormats(value); };
  const updateHolding = (value: HoldingForm) => { edit(); setHolding(value); };
  const toggleSection = (section: AddSectionName) => dispatchSections({ type: "toggle", section });
  const seriesName = series.find((row) => row.name.trim())?.name.trim();
  const seasonCount = coverageToInput(coverage.rows).length;
  const editionSummary = [
    name.trim() || edition.trim(),
    publisher.trim(),
    releaseYear.trim() || year.trim(),
    seriesName,
    workType === "TV_SERIES" && seasonCount > 0 ? `${seasonCount} ${seasonCount === 1 ? "season" : "seasons"}` : "",
  ].filter(Boolean).join(" · ");
  const identifierCount = identifiers.filter((row) => row.value.trim()).length;
  const aiIdentifiers = aiDraft?.accepted.includes("release.identifiers")
    ? aiDraft.candidate?.suggested["release.identifiers"]?.value
    : undefined;
  const saveSummary = existingWorkId ? "Saves new edition" : owned ? "Saves title + 1 copy" : "Saves unowned title";

  const aiPanel =
    !existingWorkId && aiStatus.enabled ? (
      <section className="flex flex-col min-w-0 gap-2 rounded-xl border bg-card p-2 sm:p-3" aria-label="AI assistance" data-testid="ai-entry">
        {!aiStatus.usable ? (
          <p className="text-sm text-muted-foreground">AI assistance is unavailable: {(aiStatus.status?.reason && UNUSABLE_REASONS[aiStatus.status.reason]) || "it is not ready."}</p>
        ) : aiPanelState.kind === "assist" ? (
          <AiAssist
            key={aiPanelState.source.kind === "photo" ? `${aiPanelState.source.file.name}-${aiPanelState.source.file.lastModified}` : "text"}
            source={aiPanelState.source}
            workTypeHint={type}
            onClose={closeAi}
            renderResult={(analysis) => <AiNewEntryReview analysis={analysis} onUse={useAiChoice} onClose={closeAi} />}
          />
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="outline" onClick={() => showAi({ kind: "assist", source: { kind: "text" } })}>
              <Sparkles className="size-4" aria-hidden /> Describe it
            </Button>
            {photoAllowed(aiStatus.status) && <AiPhotoButton onFile={(file) => showAi({ kind: "assist", source: { kind: "photo", file } })} />}

          </div>
        )}
      </section>
    ) : null;

  return (
    <div className="flex min-w-0 max-w-xl flex-col gap-3">
    <h1 className="font-serif text-2xl">{existingWorkId ? "Add an edition" : "Add a title"}</h1>
    {aiPanel && <fieldset disabled={busy} className="contents">{aiPanel}</fieldset>}
    <form ref={formRef} onChangeCapture={edit} onSubmit={onSubmit} className="flex min-w-0 max-w-xl flex-col gap-3" noValidate>
      <fieldset disabled={busy} className="contents">
      {aiDraft && (
        <Alert data-testid="ai-in-use">
          {aiDraft.candidate ? (
            <>
              <p className="flex flex-wrap items-center gap-2 font-medium">
                Prefilled from an AI suggestion <AiBadge />
              </p>
              <p className="mt-1">
                Check every field. Values you leave as the AI wrote them are saved with the AI as their source; anything you change is saved as yours. This entry cannot be marked Verified from the AI suggestion alone.
              </p>
            </>
          ) : (
            <p className="font-medium">The AI suggested nothing to fill in. You can still keep the photo you sent.</p>
          )}
          {aiDraft.accepted.includes("work.creators") && <p className="mt-1 break-words">Creators from the AI: {formatValue(aiDraft.candidate?.suggested["work.creators"]?.value)}</p>}
          {aiDraft.analysis.source.kind === "UPLOAD" && (
            <label className="mt-1 flex min-h-11 items-center gap-2" data-testid="ai-keep-photo-form">
              <input type="checkbox" className="size-5" checked={aiDraft.keepPhoto === true} disabled={!aiDraft.analysis.source.attachable} onChange={(e) => setAiDraft({ ...aiDraft, keepPhoto: e.target.checked })} />
              <span>
                Keep this photo on the new entry
                <span className="block text-xs text-muted-foreground">If you don't keep it, the server deletes it within about a day.</span>
              </span>
            </label>
          )}
          <Button type="button" className="mt-2" variant="outline" size="sm" onClick={discardAiDraft}>
            Discard the AI suggestion
          </Button>
        </Alert>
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
        <Alert variant="warning">
          <p className="font-medium">An edition with this code is already in the library.</p>
          <ul className="mt-1 list-inside list-disc">
            {duplicates.map((d) => (
              <li key={d.release_id}>
                <Link className={tapLink} to={`/releases/${d.release_id}`}>
                  Open the existing edition
                </Link>
                {d.owned_count != null ? ` (${d.owned_count} owned)` : ""} to add another copy there instead.
              </li>
            ))}
          </ul>
          <Button type="button" className="mt-2" variant="outline" size="sm" disabled={busy} onClick={() => void submit(true)}>
            Create it anyway
          </Button>
        </Alert>
      )}

      <section className="flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-3 sm:p-4" aria-labelledby="add-essentials">
        <h2 id="add-essentials" className="font-serif text-lg font-semibold">Essentials</h2>
        {existingWorkId ? (
          <p className="text-sm">
            New edition of{" "}
            {existing.data ? (
              <Link className={tapLink} to={`/works/${existingWorkId}`}>
                {existing.data.title}
              </Link>
            ) : existing.isError ? (
              "an unknown title"
            ) : (
              "…"
            )}
            .
          </p>
        ) : (
          <>
            <div className="grid min-w-0 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
              <Field label="Type" error={errors["work.type"]}>
                {(p) => (
                  <Select {...p} value={type} onChange={(e) => setType(e.target.value as WorkType)}>
                    {WORK_TYPES.map((t) => (
                      <option key={t.value} value={t.value}>
                        {t.label}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Title" error={errors["work.title"]}>
                {(p) => <Input {...p} value={title} onChange={(e) => setTitle(e.target.value)} required />}
              </Field>
            </div>
            <div className="flex flex-col gap-2">
              <p className="text-sm font-medium">Creators</p>
              <CreatorsEditor rows={creators} onChange={(value) => { edit(); setCreators(value); }} defaultRole={type === "BOOK" ? "AUTHOR" : "DIRECTOR"} />
              <ErrorList errors={errors} prefix="work.creators" />
            </div>
          </>
        )}

        <fieldset className="flex min-w-0 flex-col gap-2 border-t pt-2">
          <legend className="pr-2 text-sm font-medium">Formats</legend>
          {quickFormats.length > 0 && (
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Common formats">
              {quickFormats.map((format) => {
                const selected = formats.some((row) => row.code === format.code);
                return (
                  <Button
                    key={format.code}
                    type="button"
                    size="sm"
                    variant={selected ? "default" : "outline"}
                    aria-pressed={selected}
                    className="rounded-full"
                    onClick={() => updateFormats(selected
                      ? formats.filter((row) => row.code !== format.code)
                      : [...formats, { code: format.code, quantity: "", description: "", technical_notes: "" }])}
                  >
                    {format.display_name}
                  </Button>
                );
              })}
            </div>
          )}
          <FormatsEditor rows={formats} onChange={updateFormats} formats={availableFormats} />
          <ErrorList errors={errors} prefix="release.formats" />
        </fieldset>

        <fieldset className="flex min-w-0 flex-col gap-2 border-t pt-1">
          <legend className="pr-2 text-sm font-medium">Your copy</legend>
          <label className="flex min-h-11 items-center gap-3 text-sm">
            <input type="checkbox" className="size-5" checked={owned} onChange={(e) => setOwned(e.target.checked)} /> I own a copy of this
          </label>
          {owned && <HoldingFields section="core" value={holding} onChange={updateHolding} errors={holdingErrors} />}
        </fieldset>
      </section>

      <OptionalSection
        title="Edition & series details"
        state={sections.edition}
        summary={editionSummary || "No details entered"}
        onToggle={() => toggleSection("edition")}
      >
        {!existingWorkId && (
          <>
            <Field label="Year first published or released" error={errors["work.original_year"]}>
              {(p) => <Input {...p} inputMode="numeric" value={year} onChange={(e) => setYear(e.target.value)} />}
            </Field>
            <div className="flex flex-col gap-2">
              <p className="text-sm font-medium">Series (optional)</p>
              <SeriesEditor rows={series} onChange={(value) => { edit(); setSeries(value); }} />
              <ErrorList errors={errors} prefix="work.series" />
            </div>
          </>
        )}
        <Field label="Name of this edition" error={errors["release.display_name"]} hint="Optional, for example “Collector's box”. Leave empty to use the formats.">
          {(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label="Edition" error={errors["release.edition_name"]}>
          {(p) => <Input {...p} value={edition} onChange={(e) => setEdition(e.target.value)} />}
        </Field>
        <Field label="Publisher or studio" error={errors["release.publisher_or_studio"]}>
          {(p) => <Input {...p} value={publisher} onChange={(e) => setPublisher(e.target.value)} />}
        </Field>
        <Field label="Edition year" error={errors["release.release_year"]}>
          {(p) => <Input {...p} inputMode="numeric" value={releaseYear} onChange={(e) => setReleaseYear(e.target.value)} />}
        </Field>
        <Field label="How well known" error={errors["release.metadata_state"]} hint="Known needs at least one format.">
          {(p) => <MetadataStateSelect {...p} value={state} onChange={setState} />}
        </Field>
        {workType === "TV_SERIES" && (
          <>
            <CoverageEditor name="this edition" value={coverage} onChange={(value) => { edit(); setCoverage(value); }} />
            <ErrorList errors={errors} prefix="release.season_coverage" />
            <ErrorList errors={errors} prefix="release.all_seasons_known" />
          </>
        )}
      </OptionalSection>

      <OptionalSection
        title="Barcodes & IDs"
        state={sections.identifiers}
        summary={`${identifierCount} ${identifierCount === 1 ? "code" : "codes"} entered${aiIdentifiers ? " · AI codes selected" : ""}`}
        onToggle={() => toggleSection("identifiers")}
      >
        {aiIdentifiers !== undefined && <p className="wrap-anywhere text-sm">Codes from the AI: {formatValue(aiIdentifiers)}</p>}
        <p className="text-xs text-muted-foreground">Separators are fine when typing a code.</p>
        <IdentifierRows rows={identifiers} onChange={(value) => { edit(); setIdentifiers(value); }} errors={errors} />
        <ErrorList errors={Object.fromEntries(Object.entries(errors).filter(([k]) => !/^release\.identifiers\.\d+\.value$/.test(k)))} prefix="release.identifiers" />
      </OptionalSection>

      {owned && (
        <OptionalSection title="Owner, dates & purchase" state={sections.holding} onToggle={() => toggleSection("holding")}>
          <HoldingFields section="details" value={holding} onChange={updateHolding} errors={holdingErrors} />
        </OptionalSection>
      )}

      <div className="sc-glass sticky bottom-[calc(4.5rem+env(safe-area-inset-bottom))] z-10 -mx-4 flex items-center justify-between gap-3 border-t px-4 py-3 sm:mx-0 sm:rounded-xl sm:border md:bottom-0">
        <p className="text-sm font-medium">{saveSummary}</p>
        <Button type="submit" className="shrink-0" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </div>
      </fieldset>
    </form>
    </div>
  );
}
