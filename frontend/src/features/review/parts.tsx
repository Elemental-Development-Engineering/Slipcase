import { queryKeys } from "@/lib/api/query-keys";
import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import { images, variantSrc } from "@/lib/api/images";
import type { ProposalView } from "@/lib/api/proposals";
import { cn, tapLink } from "@/lib/utils";
import { STATUS_LABELS, formatValue } from "./model";

/* Shared bits of the review screens (M6-06). Everything an agent supplied is rendered as text. */

const STATUS_CLASS: Record<string, string> = {
  PENDING: "bg-muted",
  APPROVED: "bg-muted",
  REJECTED: "bg-danger-bg text-danger",
  WITHDRAWN: "bg-warn-bg",
};

export function StatusBadge({ status }: { status: string }) {
  return <span className={cn("rounded px-1.5 py-0.5 text-xs font-normal", STATUS_CLASS[status])}>{STATUS_LABELS[status] ?? status}</span>;
}

export function StaleBadge() {
  return <span className="rounded border bg-warn-bg px-1.5 py-0.5 text-xs font-normal">Changed since proposed</span>;
}

/** A diff value as wrapped plain text (lists one item per line). */
export function Value({ value, className }: { value: unknown; className?: string }) {
  const text = formatValue(value);
  const empty = text === "(none)" || text === "(empty)";
  return <span className={cn("whitespace-pre-wrap [overflow-wrap:anywhere]", empty && "text-muted-foreground", className)}>{text}</span>;
}

/** One evidence photo: the 320 px variant, linking to the 1200 px one. Unknown ids stay text. */
function EvidenceImage({ id, n }: { id: string; n: number }) {
  const q = useQuery({ queryKey: queryKeys.image.detail(id), queryFn: () => images.get(id), retry: false });
  const small = q.data ? variantSrc(q.data, 320) : undefined;
  const large = q.data ? (variantSrc(q.data, 1200) ?? small) : undefined;
  if (q.isPending) return <li className="text-sm text-muted-foreground">Loading photo {n}…</li>;
  if (!small || !large) {
    const gone = q.error instanceof ApiError && q.error.status === 404;
    return (
      <li className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
        Photo {n} {gone ? "no longer exists" : "is not available"} ({id})
      </li>
    );
  }
  return (
    <li>
      <a href={large} target="_blank" rel="noreferrer" className="block size-28 overflow-hidden rounded-md border bg-muted" aria-label={`Open evidence photo ${n}`}>
        <img src={small} alt={`Evidence photo ${n}`} loading="lazy" className="size-full object-cover" />
      </a>
    </li>
  );
}

export function Evidence({ evidence }: { evidence: ProposalView["evidence"] }) {
  const { identifiers, image_ids, provider_refs, notes } = evidence;
  if (!identifiers.length && !image_ids.length && !provider_refs.length && !notes) {
    return <p className="text-sm text-muted-foreground">No evidence was attached.</p>;
  }
  return (
    <div className="flex flex-col gap-3 text-sm">
      {identifiers.length > 0 && (
        <div>
          <h3 className="font-medium">Identifiers</h3>
          <ul className="list-disc pl-5">
            {identifiers.map((i, n) => (
              <li key={n} className="[overflow-wrap:anywhere]">
                {i.scheme ? `${i.scheme} ` : ""}
                <code>{i.value}</code>
                {i.symbology ? ` (${i.symbology})` : ""}
              </li>
            ))}
          </ul>
        </div>
      )}
      {image_ids.length > 0 && (
        <div>
          <h3 className="font-medium">Photos</h3>
          <ul className="mt-1 flex flex-wrap gap-2" aria-label="Evidence photos">
            {image_ids.map((id, n) => (
              <EvidenceImage key={id} id={id} n={n + 1} />
            ))}
          </ul>
        </div>
      )}
      {provider_refs.length > 0 && (
        <div>
          <h3 className="font-medium">Provider records consulted</h3>
          <ul className="list-disc pl-5">
            {provider_refs.map((r, n) => (
              // The URL is the agent's claim: shown as text, never as a link.
              <li key={n} className="[overflow-wrap:anywhere]">
                {r.provider}: <code>{r.ref}</code>
                {r.url ? ` (${r.url})` : ""}
              </li>
            ))}
          </ul>
        </div>
      )}
      {notes && (
        <div>
          <h3 className="font-medium">Notes</h3>
          <p className="max-w-prose whitespace-pre-wrap [overflow-wrap:anywhere]">{notes}</p>
        </div>
      )}
    </div>
  );
}

export const backLink = `${tapLink} self-start text-sm text-muted-foreground`;
