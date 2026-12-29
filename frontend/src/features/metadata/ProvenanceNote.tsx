import { Provenance } from "@elemental-joinery/ui";
import type { FieldProvenance } from "@/lib/api/metadata";
import { fieldLabel, providerName } from "./candidate-model";

type Prov = Record<string, FieldProvenance> | undefined;

/**
 * Subtle "where did this come from" list. Only fields filled from a provider (or inferred) are
 * listed; fields a person entered need no note.
 */
export function ProvenanceNote({ scope, provenance }: { scope: "work" | "release"; provenance: Prov }) {
  const entries = Object.entries(provenance ?? {}).filter(([, p]) => p.source !== "MANUAL_ENTRY");
  if (entries.length === 0) return null;
  return (
    <details className="text-xs text-muted-foreground" data-testid="provenance">
      <summary className="min-h-11 cursor-pointer py-3">Where some of this came from ({entries.length})</summary>
      <ul className="flex flex-col gap-1 pb-2">
        {entries.map(([key, p]) => (
          <li key={key}>
            <span className="text-foreground">{fieldLabel(`${scope}.${key}`)}</span>{" "}
            <Provenance source={p.source === "AI_INFERRED" ? "inferred by an AI assistant" : p.provider ? providerName(p.provider) : "a provider"} />
            {p.user_confirmed ? ", confirmed by you" : ", not yet confirmed"}
            {p.evidence ? ` (${p.evidence})` : ""}
          </li>
        ))}
      </ul>
    </details>
  );
}
