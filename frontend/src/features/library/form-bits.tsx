import { tapLink } from "@/lib/utils";
import { Link } from "react-router";
import type { HoldingBrief, MetadataState } from "@/lib/api/types";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/input";
import { CONDITIONS, HOLDING_STATUSES, METADATA_STATES, OWNERSHIP_KINDS, labelOf } from "@/lib/labels";
import { ConflictAlert, type useSave } from "./edit-support";

export function MetadataStateSelect({ id, value, onChange, ...rest }: { id: string; value: string; onChange: (v: MetadataState) => void } & Record<string, unknown>) {
  return (
    <Select id={id} {...rest} value={value} onChange={(e) => onChange(e.target.value as MetadataState)}>
      {METADATA_STATES.map((s) => (
        <option key={s.value} value={s.value}>
          {s.label}
        </option>
      ))}
    </Select>
  );
}

export function FormActions({ busy, onCancel }: { busy: boolean; onCancel: () => void }) {
  return (
    <div className="flex gap-2">
      <Button type="submit" disabled={busy}>
        {busy ? "Saving…" : "Save changes"}
      </Button>
      <Button type="button" variant="outline" onClick={onCancel} disabled={busy}>
        Cancel
      </Button>
    </div>
  );
}

export function FailureView({ failure, onReload }: { failure: ReturnType<typeof useSave>["failure"]; onReload: () => void }) {
  if (!failure) return null;
  if (failure.conflict) return <ConflictAlert onReload={onReload} />;
  return failure.message ? <Alert variant="danger">{failure.message}</Alert> : null;
}

/** One copy on a Work or Release page: every attribute needed to tell two copies apart. */
export function HoldingLine({ h, releaseLabel }: { h: HoldingBrief; releaseLabel?: string }) {
  const place = h.location ? (
    <Link className={tapLink} to={`/locations/${h.location.id}`}>
      {h.location.path.join(" › ")}
    </Link>
  ) : h.digital_provider ? (
    <Link className={tapLink} to={`/providers/${h.digital_provider.id}`}>
      {h.digital_provider.label}
    </Link>
  ) : (
    <span className="text-muted-foreground">{h.ownership_kind === "PHYSICAL" ? "Location not recorded" : "Provider not recorded"}</span>
  );
  const bits = [
    releaseLabel,
    labelOf(OWNERSHIP_KINDS, h.ownership_kind),
    labelOf(HOLDING_STATUSES, h.status),
    h.condition ? `Condition: ${labelOf(CONDITIONS, h.condition)}` : null,
    h.owner_person ? `Owner: ${h.owner_person.display_name}` : null,
  ].filter(Boolean);
  const name = [releaseLabel, labelOf(OWNERSHIP_KINDS, h.ownership_kind), h.location?.path.join(" › ") ?? h.digital_provider?.label].filter(Boolean).join(", ");
  return (
    <li className="flex items-start justify-between gap-2 rounded-md border p-3">
      <div className="text-sm">
        <p>{bits.join(" · ")}</p>
        <p>{place}</p>
      </div>
      <Button asChild variant="ghost" size="sm">
        <Link to={`/holdings/${h.id}`} aria-label={`Edit copy: ${name}`}>
          Edit
        </Link>
      </Button>
    </li>
  );
}
