import { queryKeys } from "@/lib/api/query-keys";
import { tapLink } from "@/lib/utils";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { FormatBrief, MetadataState, ReleaseSummary, SeasonSummary, WorkDetail, WorkPatch } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/field";
import { useReferenceData } from "@/lib/reference";
import { COVERAGE_STATUSES, CREATOR_ROLES, METADATA_STATES, SERIES_KINDS, WORK_TYPES, labelOf } from "@/lib/labels";
import { diffPatch, parseYear, textOrNull, useSave, yearOrNull, YEAR_ERROR } from "./edit-support";
import { AddCopyAction } from "./AddCopyForm";
import { CreatorsEditor, SeriesEditor, creatorRowsFrom, creatorsToInput, seriesRowsFrom, seriesToInput } from "./editors";
import { FailureView, FormActions, HoldingLine, MetadataStateSelect } from "./form-bits";
import { useAuth } from "@/features/auth/auth";
import { IdentifiersPanel } from "./identifiers-panel";
import { PhotoPanel } from "@/features/images/PhotoPanel";
import { CandidatesPanel, useOpenCandidates } from "@/features/metadata/CandidatesPanel";
import { ProvenanceNote } from "@/features/metadata/ProvenanceNote";
import { WorkActivityPanel } from "@/features/activity/WorkActivityPanel";
import { Sheet } from "@/components/ui/sheet";
import { DetailCover, DetailPill, useDetailEditor, useDetailTabs } from "./detail-layout";

/** "Blu-ray ×3, DVD" (quantity shown only when known and above one). */
export function formatsText(formats: FormatBrief[]): string {
  return formats.map((f) => (f.quantity && f.quantity > 1 ? `${f.display_name} ×${f.quantity}` : f.display_name)).join(", ");
}

/* ----------------------------- Work edit ----------------------------- */

function WorkEditForm({ work, onClose, onReload }: { work: WorkDetail; onClose: () => void; onReload: () => void }) {
  const qc = useQueryClient();
  const initial = {
    title: work.title,
    sort_title: work.sort_title ?? "",
    description: work.description ?? "",
    original_year: work.original_year?.toString() ?? "",
    primary_language: work.primary_language ?? "",
    metadata_state: work.metadata_state as string,
  };
  const [f, setF] = useState(initial);
  const [creators, setCreators] = useState(() => creatorRowsFrom(work.creators));
  const [series, setSeries] = useState(() => seriesRowsFrom(work.series));
  const [clientErr, setClientErr] = useState<Record<string, string>>({});
  const { busy, failure, save } = useSave(onClose);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const year = parseYear(f.original_year);
    if (year.kind === "invalid") return setClientErr({ original_year: YEAR_ERROR });
    setClientErr({});
    const norm = (v: typeof f) => ({
      title: v.title.trim(),
      sort_title: textOrNull(v.sort_title),
      description: textOrNull(v.description),
      original_year: yearOrNull(v.original_year),
      primary_language: textOrNull(v.primary_language),
      metadata_state: v.metadata_state as MetadataState,
    });
    const body: WorkPatch = diffPatch(norm(initial), norm(f));
    // Creators and series are whole sets: send them only when something changed.
    const newCreators = creatorsToInput(creators);
    const newSeries = seriesToInput(series);
    if (JSON.stringify(newCreators) !== JSON.stringify(creatorsToInput(creatorRowsFrom(work.creators)))) body.creators = newCreators;
    if (JSON.stringify(newSeries) !== JSON.stringify(seriesToInput(seriesRowsFrom(work.series)))) body.series = newSeries;
    if (Object.keys(body).length === 0) return onClose();
    void save({ rev: work.revision, body }, async (idem) => {
      await m2.patchWork(work.id, work.revision, body, idem);
      await qc.invalidateQueries({ queryKey: queryKeys.work.detail(work.id) });
      void qc.invalidateQueries({ queryKey: queryKeys.library.all });
    });
  }

  const e = { ...(failure?.fields ?? {}), ...clientErr };
  const set = (k: keyof typeof f) => (ev: { target: { value: string } }) => setF({ ...f, [k]: ev.target.value });
  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4 wrap-anywhere" noValidate aria-label="Edit work">
      <FailureView failure={failure} onReload={onReload} />
      <Field label="Title" error={e["title"]}>{(p) => <Input {...p} value={f.title} onChange={set("title")} required />}</Field>
      <Field label="Sort title" error={e["sort_title"]}>{(p) => <Input {...p} value={f.sort_title} onChange={set("sort_title")} />}</Field>
      <Field label="Description" error={e["description"]}>{(p) => <Textarea {...p} value={f.description} onChange={set("description")} />}</Field>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Year" error={e["original_year"]}>{(p) => <Input {...p} inputMode="numeric" value={f.original_year} onChange={set("original_year")} />}</Field>
        <Field label="Language" error={e["primary_language"]}>{(p) => <Input {...p} value={f.primary_language} onChange={set("primary_language")} />}</Field>
        <Field label="How well known" error={e["metadata_state"]}>
          {(p) => <MetadataStateSelect {...p} value={f.metadata_state} onChange={(v) => setF({ ...f, metadata_state: v })} />}
        </Field>
      </div>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-medium">Creators</legend>
        <CreatorsEditor rows={creators} onChange={setCreators} defaultRole={work.type === "BOOK" ? "AUTHOR" : "DIRECTOR"} />
        {Object.entries(e).filter(([k]) => k.startsWith("creators")).map(([k, m]) => <p key={k} className="text-sm text-danger">{m}</p>)}
      </fieldset>
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-sm font-medium">Series</legend>
        <SeriesEditor rows={series} onChange={setSeries} />
        {Object.entries(e).filter(([k]) => k.startsWith("series")).map(([k, m]) => <p key={k} className="text-sm text-danger">{m}</p>)}
      </fieldset>
      {e["type"] && <p className="text-sm text-danger">{e["type"]}</p>}
      <FormActions busy={busy} onCancel={onClose} />
    </form>
  );
}

/* ------------------------------ Seasons ------------------------------ */

function SeasonSummaryView({ summary, releases }: { summary: SeasonSummary; releases: ReleaseSummary[] }) {
  const name = (id: string) => releases.find((r) => r.id === id)?.label ?? "Edition";
  return (
    <section className="flex flex-col gap-2" aria-label="Season coverage">
      <h2 className="text-lg font-medium">Seasons you own</h2>
      <p className="text-sm">{summary.label}</p>
      {summary.seasons.length > 0 && (
        <ul className="grid gap-2 sm:grid-cols-2">
          {summary.seasons.map((s) => (
            <li key={s.season_number} className="rounded-md border bg-card p-3 text-sm">
              <p className="font-medium">{s.label}</p>
              <p className="text-muted-foreground">
                {labelOf(COVERAGE_STATUSES, s.best_status)}
                {" · "}
                {s.verified ? "checked against the discs" : "not checked"}
              </p>
              <p className="text-xs text-muted-foreground">
                {s.releases.map((r) => `${name(r.release_id)}${r.episode_subset ? ` (${r.episode_subset})` : ""}`).join("; ")}
              </p>
            </li>
          ))}
        </ul>
      )}
      {summary.releases_not_fully_listed.length > 0 && (
        <p className="text-sm text-muted-foreground">Seasons not fully listed in: {summary.releases_not_fully_listed.map(name).join(", ")}.</p>
      )}
    </section>
  );
}

/* ------------------------------ Release card ------------------------------ */

function ReleaseCard({ work, release }: { work: WorkDetail; release: ReleaseSummary }) {
  const { canWriteCatalog } = useAuth();
  const holdings = work.holdings.filter((h) => h.release.id === release.id);
  const owned = holdings.filter((h) => h.status === "OWNED").length;
  return (
    <section className="flex flex-col gap-3 rounded-md border bg-card p-4" aria-label={`Release: ${release.label}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="font-medium">
            <Link className={tapLink} to={`/releases/${release.id}`}>
              {release.label}
            </Link>
          </h3>
          <p className="text-sm text-muted-foreground">
            {[release.edition_name, release.release_year?.toString()].filter(Boolean).join(" · ")}
            {release.edition_name || release.release_year ? " · " : ""}
            {labelOf(METADATA_STATES, release.metadata_state)}
          </p>
          {release.formats.length > 0 ? <p className="text-sm">{formatsText(release.formats)}</p> : <p className="text-sm text-muted-foreground">Format not verified</p>}
          {release.identifiers.length > 0 && (
            <p className="text-xs text-muted-foreground">{release.identifiers.map((i) => i.normalized_value).join(" · ")}</p>
          )}
          {release.coverage_label && <p className="mt-1 text-sm">{release.coverage_label}</p>}
        </div>
        {canWriteCatalog && (
          <Button asChild variant="ghost" size="sm">
            <Link to={`/releases/${release.id}`} aria-label={`Edit release ${release.label}`}>
              Edit
            </Link>
          </Button>
        )}
      </div>

      <div>
        <h4 className="mb-2 text-sm font-medium">Copies ({owned} owned)</h4>
        {holdings.length === 0 ? (
          <p className="text-sm text-muted-foreground">No copies recorded.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {holdings.map((h) => (
              <HoldingLine key={h.id} h={h} />
            ))}
          </ul>
        )}
      </div>
      {canWriteCatalog && <AddCopyAction releaseId={release.id} />}
    </section>
  );
}

/* ------------------------------ Page ------------------------------ */

export function WorkPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.work.detail(id), queryFn: () => m2.getWork(id), retry: false });

  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!q.data) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return (
      <Alert variant="danger">
        {notFound ? "That title was not found." : "Could not load this title."} <Link className={tapLink} to="/library">Back to the library</Link>
      </Alert>
    );
  }
  return <WorkDetailView key={id} work={q.data} refetch={q.refetch} />;
}

function WorkDetailView({ work: w, refetch }: { work: WorkDetail; refetch: () => Promise<{ data?: WorkDetail; isSuccess: boolean }> }) {
  const qc = useQueryClient();
  const ref = useReferenceData();
  const { canWriteCatalog } = useAuth();
  const editor = useDetailEditor(refetch);
  const candidates = useOpenCandidates(w.id);
  const tabs = useDetailTabs([
    { id: "overview", label: "Overview" },
    { id: "editions", label: "Editions", count: w.releases.length },
    { id: "photos", label: "Photos", count: w.images.total },
    { id: "metadata", label: "Metadata & IDs", dot: !!candidates.data?.items.length },
  ] as const, "overview", "Work sections");
  const formatNames = new Map((ref.data?.media_formats ?? []).map((f) => [f.code, f.display_name]));
  const owned = w.holdings.filter((h) => h.status === "OWNED");

  return (
    <article className="flex min-w-0 flex-col gap-4 wrap-anywhere">
      <Link to="/library" className={`${tapLink} self-start text-sm text-muted-foreground`}>Library</Link>
      <header className="flex items-start gap-3 rounded-2xl border bg-card p-3 sm:gap-5 sm:p-5">
        <DetailCover images={w.images} title={w.title} type={w.type} creator={w.creators[0]?.name} year={w.original_year} onOpen={() => tabs.jump("photos")} />
        <div className="flex min-w-0 flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <DetailPill>{labelOf(WORK_TYPES, w.type)}</DetailPill>
            {w.original_year != null && <DetailPill>{w.original_year}</DetailPill>}
            <DetailPill>{labelOf(METADATA_STATES, w.metadata_state)}</DetailPill>
          </div>
          <h1 className="font-serif text-2xl leading-tight sm:text-4xl">{w.title}</h1>
          {w.creators.length > 0 && (
            <ul className="flex flex-wrap gap-x-3 text-sm" aria-label="Creators">
              {w.creators.map((c, i) => (
                <li key={i}>
                  {c.name} <span className="text-muted-foreground">({labelOf(CREATOR_ROLES, c.role)}{c.role_detail ? `, ${c.role_detail}` : ""})</span>
                </li>
              ))}
            </ul>
          )}
          {w.series.length > 0 && (
            <ul className="text-sm" aria-label="Series">
              {w.series.map((s) => (
                <li key={s.series_group_id}>
                  <Link className={tapLink} to={`/library?series_id=${s.series_group_id}`}>{s.name}</Link>{" "}
                  <span className="text-muted-foreground">{s.label ? `· ${s.label} ` : ""}({labelOf(SERIES_KINDS, s.kind)})</span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-sm font-medium">
            {w.owned_holding_count > 0 ? `Owned copies: ${w.owned_holding_count}` : "Not currently owned"}
            {w.owned_formats.length > 0 && <> · {w.owned_formats.map((c) => formatNames.get(c) ?? c).join(", ")}</>}
          </p>
          {w.primary_language && <p className="text-sm text-muted-foreground">{w.primary_language}</p>}
        </div>
      </header>

      <div role="group" aria-label="Work actions" className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" onClick={() => tabs.jump("editions")}>Editions &amp; copies</Button>
        {canWriteCatalog && (
          <>
            <Button asChild size="sm"><Link to={`/add?work=${w.id}`}>+ Add edition</Link></Button>
            <Button variant="outline" size="sm" aria-haspopup="dialog" onClick={() => editor.open(w)}>Edit work</Button>
          </>
        )}
      </div>
      {tabs.navigation}
      {tabs.panel("overview", <>
        <section className="flex flex-col gap-2 rounded-xl border bg-card p-3 sm:p-4" aria-label="Ownership and shelves">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-serif text-lg font-semibold">Ownership &amp; shelves</h2>
            <Button variant="outline" size="sm" onClick={() => tabs.jump("editions")}>View editions</Button>
          </div>
          {owned.length === 0 ? <p className="text-sm text-muted-foreground">No owned copies to locate.</p> : (
            <ul className="grid gap-2 sm:grid-cols-2">
              {owned.map((h) => (
                <li key={h.id} className="rounded-lg border px-3 py-1.5 text-sm">
                  <Link className={tapLink} to={`/holdings/${h.id}`}>{h.release.label}</Link>
                  <p className="text-muted-foreground">{h.location?.path.join(" › ") ?? h.digital_provider?.label ?? (h.ownership_kind === "PHYSICAL" ? "Location not recorded" : "Provider not recorded")}</p>
                </li>
              ))}
            </ul>
          )}
        </section>
        <WorkActivityPanel work={w} />
        {w.season_summary && <SeasonSummaryView summary={w.season_summary} releases={w.releases} />}
        {w.description && <section className="max-w-prose"><h2 className="font-serif text-lg font-semibold">Synopsis</h2><p>{w.description}</p></section>}
        <ProvenanceNote scope="work" provenance={w.field_provenance} />
      </>)}
      {tabs.panel("editions", <>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-serif text-lg font-semibold">Editions &amp; copies</h2>
          {canWriteCatalog && <Button asChild variant="outline" size="sm"><Link to={`/add?work=${w.id}`}>Add an edition</Link></Button>}
        </div>
        {w.releases.length === 0 && <p className="text-sm text-muted-foreground">No releases yet.</p>}
        {w.releases.map((r) => <ReleaseCard key={r.id} work={w} release={r} />)}
      </>)}
      {tabs.panel("photos", <PhotoPanel owner={{ kind: "WORK", id: w.id }} images={w.images} canWrite={canWriteCatalog} active={tabs.tab === "photos"} />)}
      {tabs.panel("metadata", <>
        <CandidatesPanel workId={w.id} title={w.title} type={w.type} creator={w.creators[0]?.name} year={w.original_year} />
        <IdentifiersPanel
          owner="WORK"
          ownerId={w.id}
          revision={w.revision}
          identifiers={w.identifiers}
          workType={w.type}
          onChanged={() => {
            void qc.invalidateQueries({ queryKey: queryKeys.work.detail(w.id) });
            void qc.invalidateQueries({ queryKey: queryKeys.library.all });
          }}
        />
      </>)}

      <Sheet open={canWriteCatalog && editor.state.kind === "edit"} title="Edit work" onClose={editor.close}>
        {editor.state.kind === "edit" && <WorkEditForm key={editor.state.formKey} work={editor.state.record} onClose={editor.close} onReload={() => void editor.reload()} />}
      </Sheet>
    </article>
  );
}
