import { queryKeys } from "@/lib/api/query-keys";
import { useReducer, useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { m2 } from "@/lib/api/m2";
import type { WarningModel } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { emptyHoldingForm, holdingCreateFields, HoldingFields, type HoldingForm } from "./holding-fields";
import { SubmissionKey } from "@/lib/api/client";
import { useFormRequest } from "@/lib/form-request";
import { toFailure } from "./edit-support";
import { WarningList } from "./identifiers-panel";

/** Add another copy of a Release (POST /holdings). */
export function AddCopyForm({ releaseId, onClose }: { releaseId: string; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState<HoldingForm>(emptyHoldingForm);
  const request = useFormRequest<WarningModel[]>();
  const keys = useRef(new SubmissionKey());

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (request.busy) return;
    const { fields, errors } = holdingCreateFields(f);
    if (Object.keys(errors).length) return request.fail(null, errors);
    const body = { release_id: releaseId, ...fields };
    request.begin();
    try {
      const res = await m2.createHolding(body, keys.current.for(body));
      keys.current.reset();
      await qc.invalidateQueries({ queryKey: queryKeys.release.detail(releaseId) });
      void qc.invalidateQueries({ queryKey: queryKeys.work.all });
      void qc.invalidateQueries({ queryKey: queryKeys.library.all });
      request.succeed(res.warnings);
      if (!res.warnings.length) onClose();
    } catch (e) {
      const failure = toFailure(e);
      request.fail(failure.message, failure.fields);
    }
  }

  if (request.state.status === "saved") {
    return (
      <div className="flex flex-col gap-2">
        <Alert>Copy added.</Alert>
        <WarningList warnings={request.state.result} />
        <Button variant="outline" onClick={onClose}>
          Done
        </Button>
      </div>
    );
  }
  return (
    <form onChangeCapture={request.reset} onSubmit={(e) => void onSubmit(e)} className="flex flex-col gap-4 rounded-md border bg-card p-4" noValidate aria-label="Add a copy">
      {request.error && <Alert variant="danger">{request.error}</Alert>}
      <HoldingFields value={f} onChange={setF} errors={request.fields} />
      <div className="flex gap-2">
        <Button type="submit" disabled={request.busy}>
          {request.busy ? "Saving…" : "Add copy"}
        </Button>
        <Button type="button" variant="outline" onClick={onClose} disabled={request.busy}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

type AddCopyState = { kind: "closed" } | { kind: "open" };

export function AddCopyAction({ releaseId }: { releaseId: string }) {
  const [state, setState] = useReducer((_: AddCopyState, next: AddCopyState) => next, { kind: "closed" });
  return state.kind === "open" ? (
    <AddCopyForm releaseId={releaseId} onClose={() => setState({ kind: "closed" })} />
  ) : (
    <Button variant="outline" onClick={() => setState({ kind: "open" })} className="self-start">
      Add another copy
    </Button>
  );
}
