import { queryKeys } from "@/lib/api/query-keys";
import { tapLink } from "@/lib/utils";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { m2 } from "@/lib/api/m2";
import type { HoldingView } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { CONDITIONS, HOLDING_STATUSES, OWNERSHIP_KINDS, labelOf } from "@/lib/labels";
import { Field } from "@/components/field";
import { Select } from "@/components/ui/input";
import { useAuth } from "@/features/auth/auth";
import { PhotoPanel } from "@/features/images/PhotoPanel";
import { formatMinor } from "@/lib/reference";
import { Sheet } from "@/components/ui/sheet";
import { DetailCover, DetailPill, useDetailEditor, useDetailTabs } from "./detail-layout";
import { useSave } from "./edit-support";
import { FailureView, FormActions } from "./form-bits";
import { HoldingFields, holdingFormFrom, holdingPatch, type HoldingForm } from "./holding-fields";

function HoldingEditForm({ holding, onClose, onReload }: { holding: HoldingView; onClose: () => void; onReload: () => void }) {
  const qc = useQueryClient();
  const initial = holdingFormFrom(holding);
  const [f, setF] = useState<HoldingForm>(initial);
  const [clientErr, setClientErr] = useState<Record<string, string>>({});
  const [releaseId, setReleaseId] = useState(holding.release.id);
  const { busy, failure, save } = useSave(onClose);
  const workId = holding.works[0]?.id ?? "";
  const siblings = useQuery({ queryKey: queryKeys.work.detail(workId), queryFn: () => m2.getWork(workId), enabled: workId !== "", retry: false });
  const releases = siblings.data?.releases ?? [];

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const { patch, errors } = holdingPatch(initial, f);
    if (releaseId !== holding.release.id) patch.release_id = releaseId;
    setClientErr(errors);
    if (Object.keys(errors).length) return;
    if (Object.keys(patch).length === 0) return onClose();
    void save({ rev: holding.revision, patch }, async (idem) => {
      await m2.patchHolding(holding.id, holding.revision, patch, idem);
      await qc.invalidateQueries({ queryKey: queryKeys.holding.detail(holding.id) });
      void qc.invalidateQueries({ queryKey: queryKeys.release.all });
      void qc.invalidateQueries({ queryKey: queryKeys.work.all });
      void qc.invalidateQueries({ queryKey: queryKeys.library.all });
    });
  }

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4 wrap-anywhere" noValidate aria-label="Edit copy">
      <FailureView failure={failure} onReload={onReload} />
      <HoldingFields value={f} onChange={setF} errors={{ ...(failure?.fields ?? {}), ...clientErr }} showStatus />
      {releases.length > 1 && (
        <Field label="Move to another release" error={failure?.fields["release_id"]} hint="Moves this copy to a different edition of the same title.">
          {(p) => (
            <Select {...p} value={releaseId} onChange={(ev) => setReleaseId(ev.target.value)}>
              {releases.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
      <FormActions busy={busy} onCancel={onClose} />
    </form>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 border-b pb-2 last:border-b-0 last:pb-0 sm:flex-row sm:items-baseline sm:gap-4">
      <dt className="w-40 shrink-0 text-sm text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-sm">{children}</dd>
    </div>
  );
}

export function HoldingPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.holding.detail(id), queryFn: () => m2.getHolding(id), retry: false });

  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!q.data) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return (
      <Alert variant="danger">
        {notFound ? "That copy was not found." : "Could not load this copy."} <Link className={tapLink} to="/library">Back to the library</Link>
      </Alert>
    );
  }
  return <HoldingDetailView key={id} holding={q.data} refetch={q.refetch} />;
}

function HoldingDetailView({ holding: h, refetch }: { holding: HoldingView; refetch: () => Promise<{ data?: HoldingView; isSuccess: boolean }> }) {
  const { canWriteCatalog } = useAuth();
  const editor = useDetailEditor(refetch);
  const tabs = useDetailTabs([
    { id: "details", label: "Details" },
    { id: "photos", label: "Photos", count: h.images.total },
  ] as const, "details", "Copy sections");
  const work = h.works[0];
  const kind = labelOf(OWNERSHIP_KINDS, h.ownership_kind);

  return (
    <article className="flex min-w-0 flex-col gap-4 wrap-anywhere">
      <Link to={work ? `/works/${work.id}` : "/library"} className={`${tapLink} self-start text-sm text-muted-foreground`}>
        {work?.title ?? "Library"}
      </Link>
      <header className="rounded-2xl border bg-card p-3 sm:p-5">
        <div className="flex items-start gap-3 sm:gap-5">
          <DetailCover images={h.images} fallback={work?.cover} title={work?.title ?? h.release.label} type={work?.type ?? "FILM"} onOpen={() => tabs.jump("photos")} />
          <div className="flex min-w-0 flex-col items-start gap-1.5">
            <DetailPill>{labelOf(HOLDING_STATUSES, h.status)}</DetailPill>
            <h1 className="font-serif text-2xl leading-tight sm:text-4xl">{kind}</h1>
            <Link className={`${tapLink} text-sm`} to={`/releases/${h.release.id}`}>{h.release.label}</Link>
          </div>
        </div>
        {canWriteCatalog && <Button className="mt-3" variant="outline" size="sm" aria-haspopup="dialog" onClick={() => editor.open(h)}>Edit copy</Button>}
      </header>
      {tabs.navigation}
      {tabs.panel("details", (
        <dl className="flex flex-col gap-2 rounded-xl border bg-card p-3 sm:p-4">
          <Row label="Works">
            {h.works.map((w, i) => (
              <span key={w.id}>
                {i > 0 && ", "}
                <Link className={tapLink} to={`/works/${w.id}`}>
                  {w.title}
                </Link>
              </span>
            ))}
          </Row>
          <Row label="Status">{labelOf(HOLDING_STATUSES, h.status)}</Row>
          {h.ownership_kind === "PHYSICAL" ? (
            <>
              <Row label="Location">
                {h.location ? (
                  <Link className={tapLink} to={`/locations/${h.location.id}`}>
                    {h.location.path.join(" › ")}
                  </Link>
                ) : (
                  "Not recorded"
                )}
              </Row>
            </>
          ) : (
            <Row label="Digital provider">
              {h.digital_provider ? (
                <Link className={tapLink} to={`/providers/${h.digital_provider.id}`}>
                  {h.digital_provider.label}
                </Link>
              ) : (
                "Not recorded"
              )}
            </Row>
          )}
          <Row label="Condition">{h.condition ? labelOf(CONDITIONS, h.condition) : h.ownership_kind === "PHYSICAL" ? "Not recorded" : "Not applicable"}</Row>
          <Row label="Owner">{h.owner_person?.display_name ?? "Household (not assigned)"}</Row>
          <Row label="Acquired on">{h.acquired_on ?? "Not recorded"}</Row>
          <Row label="Price paid">
            {h.purchase_amount_minor != null && h.currency_code ? `${formatMinor(h.purchase_amount_minor, h.currency_code)} ${h.currency_code}` : "Not recorded"}
          </Row>
          <Row label="Notes">{h.notes || "Not recorded"}</Row>
          <Row label="Last changed">
            {h.updated_at} by {h.modified_by}
          </Row>
        </dl>
      ))}
      {tabs.panel("photos", <PhotoPanel owner={{ kind: "HOLDING", id: h.id }} images={h.images} canWrite={canWriteCatalog} active={tabs.tab === "photos"} />)}

      <Sheet open={canWriteCatalog && editor.state.kind === "edit"} title="Edit copy" onClose={editor.close}>
        {editor.state.kind === "edit" && <HoldingEditForm key={editor.state.formKey} holding={editor.state.record} onClose={editor.close} onReload={() => void editor.reload()} />}
      </Sheet>
    </article>
  );
}
