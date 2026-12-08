import { queryKeys } from "@/lib/api/query-keys";
import { tapLink } from "@/lib/utils";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { Cut, MetadataState, ReleaseDetail, ReleasePatch } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/field";
import { useReferenceData } from "@/lib/reference";
import { CUTS, METADATA_STATES, WORK_TYPES, labelOf } from "@/lib/labels";
import { diffPatch, parseYear, textOrNull, useSave, yearOrNull, YEAR_ERROR } from "./edit-support";
import { AddCopyAction } from "./AddCopyForm";
import {
  ContentsEditor,
  ErrorList,
  FormatsEditor,
  contentRowsFrom,
  contentsToInput,
  formatRowsFrom,
  formatsToInput,
} from "./editors";
import { FailureView, FormActions, HoldingLine, MetadataStateSelect } from "./form-bits";
import { useAuth } from "@/features/auth/auth";
import { IdentifiersPanel } from "./identifiers-panel";
import { formatsText } from "./WorkPage";
import { PhotoPanel } from "@/features/images/PhotoPanel";
import { CandidatesPanel } from "@/features/metadata/CandidatesPanel";
import { ProvenanceNote } from "@/features/metadata/ProvenanceNote";
import { Sheet } from "@/components/ui/sheet";
import { DetailCover, DetailPill, useDetailEditor, useDetailTabs } from "./detail-layout";

function ReleaseEditForm({ release, onClose, onReload }: { release: ReleaseDetail; onClose: () => void; onReload: () => void }) {
  const qc = useQueryClient();
  const ref = useReferenceData();
  const initial = {
    display_name: release.display_name ?? "",
    edition_name: release.edition_name ?? "",
    publisher_or_studio: release.publisher_or_studio ?? "",
    release_year: release.release_year?.toString() ?? "",
    release_date: release.release_date ?? "",
    region_code: release.region_code ?? "",
    language: release.language ?? "",
    packaging: release.packaging ?? "",
    cut: release.cut ?? "",
    notes: release.notes ?? "",
    metadata_state: release.metadata_state as string,
  };
  const [f, setF] = useState(initial);
  const [formats, setFormats] = useState(() => formatRowsFrom(release.formats));
  const [contents, setContents] = useState(() => contentRowsFrom(release.contents));
  const [clientErr, setClientErr] = useState<Record<string, string>>({});
  const { busy, failure, save } = useSave(onClose);

  // Registry plus any code already on the release (so an unexpected code never disappears from the list).
  const registry = ref.data?.media_formats ?? [];
  const known = new Set(registry.map((r) => r.code));
  const allFormats = [...registry, ...release.formats.filter((x) => !known.has(x.code)).map((x) => ({ code: x.code, display_name: x.display_name, kind: x.kind, built_in: true, sort_order: 0 }))];

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (parseYear(f.release_year).kind === "invalid") return setClientErr({ release_year: YEAR_ERROR });
    setClientErr({});
    const norm = (v: typeof f) => ({
      display_name: textOrNull(v.display_name),
      edition_name: textOrNull(v.edition_name),
      publisher_or_studio: textOrNull(v.publisher_or_studio),
      release_year: yearOrNull(v.release_year),
      release_date: textOrNull(v.release_date),
      region_code: textOrNull(v.region_code),
      language: textOrNull(v.language),
      packaging: textOrNull(v.packaging),
      cut: (textOrNull(v.cut) as Cut | null) ?? null,
      notes: textOrNull(v.notes),
      metadata_state: v.metadata_state as MetadataState,
    });
    const body: ReleasePatch = diffPatch(norm(initial), norm(f));
    // formats and contents are whole sets: send them only when changed.
    const newFormats = formatsToInput(formats);
    const newContents = contentsToInput(contents);
    if (JSON.stringify(newFormats) !== JSON.stringify(formatsToInput(formatRowsFrom(release.formats)))) body.formats = newFormats;
    if (JSON.stringify(newContents) !== JSON.stringify(contentsToInput(contentRowsFrom(release.contents)))) body.contents = newContents;
    if (Object.keys(body).length === 0) return onClose();
    void save({ rev: release.revision, body }, async (idem) => {
      await m2.patchRelease(release.id, release.revision, body, idem);
      await qc.invalidateQueries({ queryKey: queryKeys.release.detail(release.id) });
      void qc.invalidateQueries({ queryKey: queryKeys.work.all });
      void qc.invalidateQueries({ queryKey: queryKeys.library.all });
    });
  }

  const e = { ...(failure?.fields ?? {}), ...clientErr };
  const set = (k: keyof typeof f) => (ev: { target: { value: string } }) => setF({ ...f, [k]: ev.target.value });
  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-5 wrap-anywhere" noValidate aria-label="Edit release">
      <FailureView failure={failure} onReload={onReload} />
      <Field label="Name" error={e["display_name"]} hint="Optional. Shown instead of the formats, for example “Starfall Trilogy 4K Collection”.">
        {(p) => <Input {...p} value={f.display_name} onChange={set("display_name")} />}
      </Field>
      <Field label="Edition" error={e["edition_name"]}>{(p) => <Input {...p} value={f.edition_name} onChange={set("edition_name")} />}</Field>
      <Field label="Publisher or studio" error={e["publisher_or_studio"]}>{(p) => <Input {...p} value={f.publisher_or_studio} onChange={set("publisher_or_studio")} />}</Field>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Edition year" error={e["release_year"]}>{(p) => <Input {...p} inputMode="numeric" value={f.release_year} onChange={set("release_year")} />}</Field>
        <Field label="Release date" error={e["release_date"]}>{(p) => <Input {...p} type="date" value={f.release_date} onChange={set("release_date")} />}</Field>
        <Field label="Language" error={e["language"]}>{(p) => <Input {...p} value={f.language} onChange={set("language")} />}</Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Region" error={e["region_code"]}>{(p) => <Input {...p} value={f.region_code} onChange={set("region_code")} />}</Field>
        <Field label="Packaging" error={e["packaging"]}>{(p) => <Input {...p} value={f.packaging} onChange={set("packaging")} />}</Field>
        <Field label="Cut" error={e["cut"]}>
          {(p) => (
            <Select {...p} value={f.cut} onChange={set("cut")}>
              <option value="">Not recorded</option>
              {CUTS.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <Field label="How well known" error={e["metadata_state"]} hint="Known needs at least one format.">
        {(p) => <MetadataStateSelect {...p} value={f.metadata_state} onChange={(v) => setF({ ...f, metadata_state: v })} />}
      </Field>

      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-medium">Formats</legend>
        {ref.isPending ? <p className="text-sm text-muted-foreground">Loading formats…</p> : <FormatsEditor rows={formats} onChange={setFormats} formats={allFormats} />}
        <ErrorList errors={e} prefix="formats" />
      </fieldset>

      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-medium">Works in this release</legend>
        <ContentsEditor rows={contents} onChange={setContents} />
        <ErrorList errors={e} prefix="contents" />
      </fieldset>

      <Field label="Notes" error={e["notes"]}>{(p) => <Textarea {...p} value={f.notes} onChange={set("notes")} />}</Field>
      <FormActions busy={busy} onCancel={onClose} />
    </form>
  );
}

export function ReleasePage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.release.detail(id), queryFn: () => m2.getRelease(id), retry: false });
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!q.data) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return (
      <Alert variant="danger">
        {notFound ? "That release was not found." : "Could not load this release."} <Link className={tapLink} to="/library">Back to the library</Link>
      </Alert>
    );
  }
  return <ReleaseDetailView key={id} release={q.data} refetch={q.refetch} />;
}

function ReleaseDetailView({ release: r, refetch }: { release: ReleaseDetail; refetch: () => Promise<{ data?: ReleaseDetail; isSuccess: boolean }> }) {
  const qc = useQueryClient();
  const { canWriteCatalog } = useAuth();
  const editor = useDetailEditor(refetch);
  const tabs = useDetailTabs([
    { id: "details", label: "Details & Copies" },
    { id: "photos", label: "Photos", count: r.images.total },
    { id: "metadata", label: "Metadata & IDs" },
  ] as const, "details", "Release sections");
  const owned = r.holdings.filter((h) => h.status === "OWNED").length;
  const details = [r.edition_name, r.publisher_or_studio, r.release_date, r.language, r.packaging, r.cut ? labelOf(CUTS, r.cut) : null].filter(Boolean).join(" · ");
  const first = r.contents[0]?.work;

  return (
    <article className="flex min-w-0 flex-col gap-4 wrap-anywhere">
      <Link to={first ? `/works/${first.id}` : "/library"} className={`${tapLink} self-start text-sm text-muted-foreground`}>
        {first ? first.title : "Library"}
      </Link>
      <header className="rounded-2xl border bg-card p-3 sm:p-5">
        <div className="flex items-start gap-3 sm:gap-5">
          <DetailCover images={r.images} fallback={r.contents.find((c) => c.work.cover?.url_320)?.work.cover} title={r.label} type={first?.type ?? "FILM"} year={r.release_year} onOpen={() => tabs.jump("photos")} />
          <div className="flex min-w-0 flex-col gap-1.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <DetailPill>{labelOf(METADATA_STATES, r.metadata_state)}</DetailPill>
              {r.release_year != null && <DetailPill>{r.release_year}</DetailPill>}
              {r.region_code && <DetailPill>Region {r.region_code}</DetailPill>}
            </div>
            <h1 className="font-serif text-2xl leading-tight sm:text-4xl">{r.label}</h1>
            {r.formats.length > 0 ? <p className="text-sm">{formatsText(r.formats)}</p> : <p className="text-sm text-muted-foreground">Format not verified</p>}
            {r.coverage_label && <p className="text-sm">{r.coverage_label}</p>}
            {details && <p className="text-sm text-muted-foreground">{details}</p>}
          </div>
        </div>
        {canWriteCatalog && <Button className="mt-3" variant="outline" size="sm" aria-haspopup="dialog" onClick={() => editor.open(r)}>Edit release</Button>}
      </header>
      {tabs.navigation}
      {tabs.panel("details", <>
        <section className="flex flex-col gap-2" aria-label="Contents">
          <h2 className="text-lg font-medium">Contents</h2>
          <ol className="flex flex-col gap-2">
            {r.contents.map((c) => (
              <li key={c.sequence} className="rounded-md border bg-card p-3 text-sm">
                <p className="max-sm:flex max-sm:flex-wrap max-sm:items-center max-sm:gap-x-1">
                  {c.sequence}.{" "}
                  <Link className={tapLink} to={`/works/${c.work.id}`}>
                    {c.work.title}
                  </Link>{" "}
                  <span className="text-muted-foreground">
                    ({labelOf(WORK_TYPES, c.work.type)}, {c.content_role.toLowerCase()})
                  </span>
                </p>
                {c.coverage_label && <p className="text-muted-foreground">{c.coverage_label}</p>}
                {c.work.type === "TV_SERIES" && c.season_coverage.length === 0 && <p className="text-muted-foreground">Coverage unknown</p>}
                {c.notes && <p className="text-muted-foreground">{c.notes}</p>}
              </li>
            ))}
          </ol>
        </section>

        <section className="flex flex-col gap-3">
          <h2 className="text-lg font-medium">Copies ({owned} owned)</h2>
          {r.holdings.length === 0 ? (
            <p className="text-sm text-muted-foreground">No copies recorded.</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {r.holdings.map((h) => (
                <HoldingLine key={h.id} h={h} />
              ))}
            </ul>
          )}
          {canWriteCatalog && <AddCopyAction releaseId={r.id} />}
        </section>
        {r.notes && <section className="max-w-prose"><h2 className="font-serif text-lg font-semibold">Notes</h2><p className="text-sm">{r.notes}</p></section>}
        <ProvenanceNote scope="release" provenance={r.field_provenance} />
      </>)}
      {tabs.panel("photos", <PhotoPanel owner={{ kind: "RELEASE", id: r.id }} images={r.images} canWrite={canWriteCatalog} active={tabs.tab === "photos"} />)}
      {tabs.panel("metadata", <>
        {first && (
          <CandidatesPanel
            workId={first.id}
            releaseId={r.id}
            title={first.title}
            type={first.type}
            works={[...new Map(r.contents.map((c) => [c.work.id, c.work])).values()]}
          />
        )}
        <IdentifiersPanel
          owner="RELEASE"
          ownerId={r.id}
          revision={r.revision}
          identifiers={r.identifiers}
          onChanged={() => {
            void qc.invalidateQueries({ queryKey: queryKeys.release.detail(r.id) });
            void qc.invalidateQueries({ queryKey: queryKeys.work.all });
          }}
        />
      </>)}

      <Sheet open={canWriteCatalog && editor.state.kind === "edit"} title="Edit release" onClose={editor.close} className="md:max-w-2xl">
        {editor.state.kind === "edit" && <ReleaseEditForm key={editor.state.formKey} release={editor.state.record} onClose={editor.close} onReload={() => void editor.reload()} />}
      </Sheet>
    </article>
  );
}
