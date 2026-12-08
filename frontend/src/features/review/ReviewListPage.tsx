import { queryKeys } from "@/lib/api/query-keys";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { proposalsApi, type ProposalSummary } from "@/lib/api/proposals";
import { useUrlParams } from "@/lib/url-params";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { FilterChip } from "@/components/ui/chip";
import { cn, tapLink } from "@/lib/utils";
import { ORIGIN_LABELS, actorName, age, commandLabel, reasonLabel } from "./model";
import { StaleBadge, StatusBadge } from "./parts";

/* `/review`: the review queue (M6-06; api-contract 13.3). Reviewers only (RequireReview). */

const FILTERS = [
  { value: "PENDING", label: "Waiting for review" },
  { value: "APPROVED", label: "Approved" },
  { value: "REJECTED", label: "Rejected" },
  { value: "WITHDRAWN", label: "Withdrawn" },
  { value: "all", label: "Everything" },
] as const;
const LIMIT = 50;

export const proposalsKey = queryKeys.proposals.list;

function Row({ p }: { p: ProposalSummary }) {
  const title = [...new Set(p.commands.map(commandLabel))].join(", ") || "Proposal";
  return (
    <li className={cn("flex min-w-0 flex-col gap-1 rounded-xl border bg-card px-4 pt-2 pb-3 text-sm", p.status === "PENDING" && "border-l-4 border-l-accent")}>
      <p className="flex flex-wrap items-center gap-2">
        <Link className={`${tapLink} font-serif text-lg font-medium wrap-anywhere`} to={`/review/${p.id}`}>
          {title}
          {p.operation_count > 1 ? ` (${p.operation_count} changes)` : ""}
        </Link>
        {p.status !== "PENDING" && <StatusBadge status={p.status} />}
        {p.stale && <StaleBadge />}
      </p>
      <p className="text-muted-foreground [overflow-wrap:anywhere]">
        From {actorName(p.submitter)}
        {p.sponsor ? `, sponsored by ${actorName(p.sponsor)}` : ""} · {ORIGIN_LABELS[p.origin] ?? p.origin} ·{" "}
        <time dateTime={p.created_at} title={new Date(p.created_at).toLocaleString()}>
          {age(p.created_at)}
        </time>
      </p>
      {p.review_reasons.length > 0 && <p className="text-muted-foreground">Why it needs review: {p.review_reasons.map(reasonLabel).join("; ")}</p>}
      {p.rationale && <p className="line-clamp-2 whitespace-pre-wrap [overflow-wrap:anywhere]">{p.rationale}</p>}
      {p.reviewer && p.reviewed_at && (
        <p className="text-muted-foreground">
          Decided by {actorName(p.reviewer)} {age(p.reviewed_at)}
        </p>
      )}
    </li>
  );
}

export function ReviewListPage() {
  const [params, setParams] = useUrlParams();
  const status = FILTERS.find(({ value }) => value === params.get("status"))?.value ?? "PENDING";
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  // The queue reads oldest first (contract 13.3); decided ones newest first.
  const q = useQuery({
    queryKey: proposalsKey(status, offset),
    queryFn: () =>
      proposalsApi.list({ ...(status === "all" ? {} : { status }), sort: status === "PENDING" ? "created_at" : "-created_at", limit: LIMIT, offset }),
    retry: false,
  });
  const setFilter = (value: string) =>
    setParams((cur) => {
      if (value === "PENDING") cur.delete("status");
      else cur.set("status", value);
      cur.delete("offset");
      return cur;
    });
  const page = (o: number) =>
    setParams((cur) => {
      if (o > 0) cur.set("offset", String(o));
      else cur.delete("offset");
      return cur;
    });
  const items = q.data?.items ?? [];
  const total = q.data?.total ?? 0;
  return (
    <div className="flex flex-col gap-6">
      <h1 className="font-serif text-2xl">Review</h1>
      <p className="max-w-prose text-sm text-muted-foreground">
        Changes that agents (or people) suggested and that wait for a person to approve them. Nothing here changes the catalog until it is approved.
      </p>
      <div role="group" aria-label="Proposal status" className="no-scrollbar flex min-w-0 gap-1.5 overflow-x-auto py-0.5">
        {FILTERS.map((f) => (
          <FilterChip key={f.value} active={status === f.value} className="shrink-0 focus-visible:-outline-offset-2" onClick={() => setFilter(f.value)}>
            {f.label}
          </FilterChip>
        ))}
      </div>
      {q.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.isError && <Alert variant="danger">Could not load the review queue.</Alert>}
      {q.data && items.length === 0 && (
        <p className="text-sm text-muted-foreground">{status === "PENDING" ? "Nothing is waiting for review." : "No proposals to show."}</p>
      )}
      {items.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Proposals">
          {items.map((p) => (
            <Row key={p.id} p={p} />
          ))}
        </ul>
      )}
      {total > LIMIT && (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" size="sm" variant="outline" disabled={offset === 0} onClick={() => page(Math.max(0, offset - LIMIT))}>
            Previous
          </Button>
          <Button type="button" size="sm" variant="outline" disabled={offset + LIMIT >= total} onClick={() => page(offset + LIMIT)}>
            Next
          </Button>
          <span className="text-xs text-muted-foreground">
            {offset + 1}–{Math.min(offset + LIMIT, total)} of {total}
          </span>
        </div>
      )}
    </div>
  );
}
