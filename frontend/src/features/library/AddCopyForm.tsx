import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { m2 } from "@/lib/api/m2";
import type { WarningModel } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { emptyHoldingForm, holdingCreateFields, HoldingFields, type HoldingForm } from "./holding-fields";
import { useSave } from "./edit-support";
import { WarningList } from "./identifiers-panel";

/** Add another copy of a Release (POST /holdings). */
export function AddCopyForm({ releaseId, onClose }: { releaseId: string; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState<HoldingForm>(emptyHoldingForm);
  const [warnings, setWarnings] = useState<WarningModel[]>([]);
  const [clientErr, setClientErr] = useState<Record<string, string>>({});
  const { busy, failure, save } = useSave(() => undefined);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const { fields, errors } = holdingCreateFields(f);
    setClientErr(errors);
    if (Object.keys(errors).length) return;
    const body = { release_id: releaseId, ...fields };
    void save(body, async (idem) => {
      const res = await m2.createHolding(body, idem);
      await qc.invalidateQueries({ queryKey: ["release", releaseId] });
      void qc.invalidateQueries({ queryKey: ["work"] });
      void qc.invalidateQueries({ queryKey: ["library"] });
      if (res.warnings.length) setWarnings(res.warnings);
      else onClose();
    });
  }

  if (warnings.length) {
    return (
      <div className="flex flex-col gap-2">
        <Alert>Copy added.</Alert>
        <WarningList warnings={warnings} />
        <Button variant="outline" onClick={onClose}>
          Done
        </Button>
      </div>
    );
  }
  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4 rounded-md border bg-card p-4" noValidate aria-label="Add a copy">
      {failure?.message && <Alert variant="danger">{failure.message}</Alert>}
      <HoldingFields value={f} onChange={setF} errors={{ ...(failure?.fields ?? {}), ...clientErr }} />
      <div className="flex gap-2">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Add copy"}
        </Button>
        <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
