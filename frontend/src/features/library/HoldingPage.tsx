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
    <form onSubmit={onSubmit} className="flex flex-col gap-4 rounded-md border bg-card p-4" noValidate aria-label="Edit copy">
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
    <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-4">
      <dt className="w-40 shrink-0 text-sm text-muted-foreground">{label}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}

export function HoldingPage() {
  const { id = "" } = useParams();
  const q = useQuery({ queryKey: queryKeys.holding.detail(id), queryFn: () => m2.getHolding(id), retry: false });
  const [editing, setEditing] = useState(false);
  const { canWriteCatalog } = useAuth();

  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError || !q.data) {
    const notFound = q.error instanceof ApiError && q.error.status === 404;
    return (
      <Alert variant="danger">
        {notFound ? "That copy was not found." : "Could not load this copy."} <Link className={tapLink} to="/library">Back to the library</Link>
      </Alert>
    );
  }
  const h = q.data;
  return (
    <article className="flex flex-col gap-6">
      <Link to={`/works/${h.works[0]?.id ?? ""}`} className="inline-flex min-h-11 items-center text-sm text-muted-foreground underline">
        {h.works[0]?.title ?? "Library"}
      </Link>
      <header className="flex items-start justify-between gap-2">
        <div>
          <h1 className="font-serif text-3xl leading-tight">{labelOf(OWNERSHIP_KINDS, h.ownership_kind)}</h1>
          <p className="text-sm text-muted-foreground max-sm:flex max-sm:flex-wrap max-sm:items-center max-sm:gap-x-1">
            <Link className={tapLink} to={`/releases/${h.release.id}`}>
              {h.release.label}
            </Link>{" "}
            · {labelOf(HOLDING_STATUSES, h.status)}
          </p>
        </div>
        {canWriteCatalog && !editing && (
          <Button variant="outline" size="sm" onClick={() => setEditing(true)}>
            Edit copy
          </Button>
        )}
      </header>

      {canWriteCatalog && editing ? (
        <HoldingEditForm key={h.revision} holding={h} onClose={() => setEditing(false)} onReload={() => void q.refetch()} />
      ) : (
        <dl className="flex flex-col gap-2">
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
              <Row label="Condition">{h.condition ? labelOf(CONDITIONS, h.condition) : "Not recorded"}</Row>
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
          <Row label="Owner">{h.owner_person?.display_name ?? "Household (not assigned)"}</Row>
          <Row label="Acquired on">{h.acquired_on ?? "Not recorded"}</Row>
          <Row label="Price paid">
            {h.purchase_amount_minor != null && h.currency_code ? `${formatMinor(h.purchase_amount_minor, h.currency_code)} ${h.currency_code}` : "Not recorded"}
          </Row>
          {h.notes && <Row label="Notes">{h.notes}</Row>}
          <Row label="Last changed">
            {h.updated_at} by {h.modified_by}
          </Row>
        </dl>
      )}

      <PhotoPanel owner={{ kind: "HOLDING", id: h.id }} images={h.images} canWrite={canWriteCatalog} />
    </article>
  );
}
