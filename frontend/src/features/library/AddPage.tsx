import { queryKeys } from "@/lib/api/query-keys";
import { useSubmission, type DuplicateMatch } from "@/features/library/submission";
import { tapLink } from "@/lib/utils";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useUrlParams } from "@/lib/url-params";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Sparkles, Trash2 } from "lucide-react";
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
            <div className="grid grid-cols-[1fr_auto] gap-2 sm:grid-cols-[12rem_1fr_auto]">
              <Select aria-label={`Identifier ${i + 1} kind`} value={r.scheme} onChange={(e) => set(i, { scheme: e.target.value as InputScheme, accept_invalid: false })}>
                {RELEASE_INPUT_SCHEMES.map((s) => (
                  <option key={s} value={s}>
                    {INPUT_SCHEME_LABELS[s]}
                  </option>
                ))}
              </Select>
              <Button type="button" variant="ghost" size="sm" aria-label={`Remove identifier ${i + 1}`} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
                <Trash2 className="size-4" aria-hidden />
              </Button>
              <Input
                aria-label={`Identifier ${i + 1} code`}
                aria-invalid={err ? true : undefined}
                autoComplete="off"
                inputMode={BARCODE_INPUT_SCHEMES.has(r.scheme) ? "numeric" : "text"}
                value={r.value}
                onChange={(e) => set(i, { value: e.target.value, accept_invalid: false })}
              />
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

export function AddPage() {
  const qc = useQueryClient();
  const [search] = useUrlParams();
  const existingWorkId = search.get("work");
  const existing = useQuery({ queryKey: queryKeys.work.detail(existingWorkId), enabled: !!existingWorkId, queryFn: () => m2.getWork(existingWorkId!), retry: false });
  const ref = useReferenceData();

  const [type, setType] = useState<WorkType>("BOOK");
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
  /** What the open AI panel reads: a description, or a photo of the new item (null: closed). */
  const [aiSource, setAiSource] = useState<AiSource | null>(null);
  const aiOpen = aiSource !== null;
  const setAiOpen = (open: boolean) => setAiSource(open ? { kind: "text" } : null);
  /** The AI suggestion the form was prefilled from; its unchanged fields are committed as confirmed. */
  const [aiDraft, setAiDraft] = useState<NewEntryChoice | null>(null);
  /**
   * What applying AI drafts overwrote. `before` holds each field as the person had it before the
   * first draft touched it; `applied` holds the AI value last written. Discarding restores a field
   * only while it still equals `applied`: a field the person edited afterwards is theirs and stays.
   */
  const aiUndo = useRef<{ before: Partial<AiFields>; applied: Partial<AiFields> } | null>(null);

  const formRef = useRef<HTMLFormElement>(null);
  const { state: submission, dispatch, edit, invalid, busy, errors, formErrors, duplicates } = useSubmission<CatalogEntryResponse>();
  const result = submission.status === "submitted" ? submission.result : null;
  useEffect(() => {
    if (Object.keys(errors).length) formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [errors]);
  const keys = useRef(new SubmissionKey());

  const workType: WorkType = existingWorkId ? (existing.data?.type ?? "BOOK") : type;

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
    setAiOpen(false);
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
    setAiOpen(false);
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

  const aiPanel =
    !existingWorkId && aiStatus.enabled ? (
      <section className="flex flex-col gap-3 rounded-md border bg-card p-3" aria-label="AI assistance" data-testid="ai-entry">
        {!aiStatus.usable ? (
          <p className="text-sm text-muted-foreground">AI assistance is unavailable: {(aiStatus.status?.reason && UNUSABLE_REASONS[aiStatus.status.reason]) || "it is not ready."}</p>
        ) : aiOpen && aiSource ? (
          <AiAssist
            key={aiSource.kind === "photo" ? `${aiSource.file.name}-${aiSource.file.lastModified}` : "text"}
            source={aiSource}
            workTypeHint={type}
            onClose={() => setAiOpen(false)}
            renderResult={(analysis) => <AiNewEntryReview analysis={analysis} onUse={useAiChoice} onClose={() => setAiOpen(false)} />}
          />
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="outline" onClick={() => setAiOpen(true)}>
              <Sparkles className="size-4" aria-hidden /> Describe it
            </Button>
            {photoAllowed(aiStatus.status) && <AiPhotoButton onFile={(file) => setAiSource({ kind: "photo", file })} />}
            <span className="text-xs text-muted-foreground">
              Optional: let an AI model suggest details from a description{photoAllowed(aiStatus.status) ? " or a photo of the cover, spine or back" : ""}. You review everything before it is saved.
            </span>
          </div>
        )}
      </section>
    ) : null;

  return (
    <div className="flex max-w-xl flex-col gap-6">
    <h1 className="font-serif text-2xl">{existingWorkId ? "Add an edition" : "Add a title"}</h1>
    {aiPanel && <fieldset disabled={busy} className="contents">{aiPanel}</fieldset>}
    <form ref={formRef} onChangeCapture={edit} onSubmit={onSubmit} className="flex max-w-xl flex-col gap-6" noValidate>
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
          {aiDraft.accepted.includes("release.identifiers") && <p className="mt-1 break-words">Codes from the AI: {formatValue(aiDraft.candidate?.suggested["release.identifiers"]?.value)}</p>}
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
        <fieldset className="flex flex-col gap-4">
          <legend className="mb-2 text-sm font-medium text-muted-foreground">The work</legend>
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
          <Field label="Year first published or released" error={errors["work.original_year"]}>
            {(p) => <Input {...p} inputMode="numeric" value={year} onChange={(e) => setYear(e.target.value)} />}
          </Field>
          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium">Creators</p>
            <CreatorsEditor rows={creators} onChange={(value) => { edit(); setCreators(value); }} defaultRole={type === "BOOK" ? "AUTHOR" : "DIRECTOR"} />
            <ErrorList errors={errors} prefix="work.creators" />
          </div>
          <div className="flex flex-col gap-2">
            <p className="text-sm font-medium">Series (optional)</p>
            <SeriesEditor rows={series} onChange={(value) => { edit(); setSeries(value); }} />
            <ErrorList errors={errors} prefix="work.series" />
          </div>
        </fieldset>
      )}

      <fieldset className="flex flex-col gap-4">
        <legend className="mb-2 text-sm font-medium text-muted-foreground">The edition you have</legend>
        <div className="flex flex-col gap-2">
          <p className="text-sm font-medium">Formats</p>
          <FormatsEditor rows={formats} onChange={(value) => { edit(); setFormats(value); }} formats={ref.data?.media_formats ?? []} />
          <ErrorList errors={errors} prefix="release.formats" />
        </div>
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
        <div className="flex flex-col gap-2">
          <p className="text-sm font-medium">Barcodes and IDs</p>
          <p className="text-xs text-muted-foreground">Type them in if you cannot scan. Separators are fine.</p>
          <IdentifierRows rows={identifiers} onChange={(value) => { edit(); setIdentifiers(value); }} errors={errors} />
          <ErrorList errors={Object.fromEntries(Object.entries(errors).filter(([k]) => !/^release\.identifiers\.\d+\.value$/.test(k)))} prefix="release.identifiers" />
        </div>
        {workType === "TV_SERIES" && (
          <>
            <CoverageEditor name="this edition" value={coverage} onChange={(value) => { edit(); setCoverage(value); }} />
            <ErrorList errors={errors} prefix="release.season_coverage" />
            <ErrorList errors={errors} prefix="release.all_seasons_known" />
          </>
        )}
      </fieldset>

      <fieldset className="flex flex-col gap-4">
        <legend className="mb-2 text-sm font-medium text-muted-foreground">Your copy</legend>
        <label className="flex min-h-11 items-center gap-3 text-sm">
          <input type="checkbox" className="size-5" checked={owned} onChange={(e) => setOwned(e.target.checked)} />I own a copy of this
        </label>
        {owned && <HoldingFields value={holding} onChange={(value) => { edit(); setHolding(value); }} errors={holdingErrors} />}
      </fieldset>

      <Button type="submit" disabled={busy}>
        {busy ? "Saving…" : "Save"}
      </Button>
      </fieldset>
    </form>
    </div>
  );
}
