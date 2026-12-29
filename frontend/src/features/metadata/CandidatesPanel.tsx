import { JobStatus } from "@elemental-joinery/ui";
import { queryKeys } from "@/lib/api/query-keys";
import { tapLink } from "@/lib/utils";
import { useId, useReducer, useState } from "react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { metadata } from "@/lib/api/metadata";
import type { WorkType } from "@/lib/api/types";
import { useAuth } from "@/features/auth/auth";
import { CandidateCard, type CandidateTarget } from "./CandidateCard";
import { MetadataSearchForm, type SearchOutcome } from "./MetadataSearchForm";
import { providerName } from "./candidate-model";
import { useEnrich } from "./useEnrich";
import { KeyRejectedNotice, ProviderNoticeView, KEY_REJECTED } from "./provider-errors";

interface Props {
  /** Work page: the Work (enrich is offered). Release page: the Release and one of its Works. */
  workId?: string | undefined;
  releaseId?: string | undefined;
  /** Prefill for manual search. */
  title: string;
  type: WorkType;
  creator?: string | undefined;
  year?: number | null | undefined;
  /**
   * Release page: every Work on the Release. With more than one, the user picks which Work an
   * unmatched suggestion (a search result) applies to; `workId` is the initial choice.
   */
  works?: { id: string; title: string; type: WorkType }[] | undefined;
}

export function useOpenCandidates(workId?: string, releaseId?: string) {
  return useQuery({
    queryKey: queryKeys.candidates.list(releaseId ? undefined : workId, releaseId),
    queryFn: () => metadata.listCandidates(releaseId ? { release_id: releaseId } : { work_id: workId! }),
    retry: false,
  });
}

type SearchPanel = { kind: "open" } | { kind: "closed" };

/** Open provider suggestions for a Work or Release, "Find metadata", and manual search. Always optional. */
export function CandidatesPanel({ workId, releaseId, title, type, creator, year, works }: Props) {
  const { canWriteCatalog } = useAuth();
  const uid = useId();
  const [search, toggleSearch] = useReducer((state: SearchPanel): SearchPanel => ({ kind: state.kind === "closed" ? "open" : "closed" }), { kind: "closed" });
  const [results, setResults] = useState<SearchOutcome | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [chosenWorkId, setChosenWorkId] = useState(workId);
  const chosen = works?.find((w) => w.id === chosenWorkId);
  const enrich = useEnrich(workId ?? "");
  const q = useOpenCandidates(workId, releaseId);
  const target: CandidateTarget = { workId: chosen?.id ?? workId, releaseId };
  const seed = chosen ? { query: chosen.title, type: chosen.type } : { query: title, type };
  const open = q.data?.items ?? [];
  const staged = new Set(open.map((c) => c.id));
  // Search results are staged unmatched candidates; a decided one is removed from `results` (onDecided).
  const searchResults = (results?.candidates ?? []).filter((c) => !staged.has(c.id) && c.status === "OPEN");
  const busy = enrich.state.phase === "queuing" || enrich.state.phase === "running";

  return (
    <section className="flex flex-col gap-3" aria-label="Metadata suggestions">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-medium">Suggested metadata</h2>
        {canWriteCatalog && (
          <div className="flex flex-wrap gap-2">
            {workId && !releaseId && (
              <Button variant="outline" size="sm" disabled={busy} onClick={() => void enrich.start()}>
                {busy ? "Looking…" : "Find metadata"}
              </Button>
            )}
            <Button variant="outline" size="sm" aria-expanded={search.kind === "open"} onClick={toggleSearch}>
              Search by title
            </Button>
          </div>
        )}
      </div>

      {enrich.state.phase === "queuing" && <Alert>Starting the lookup…</Alert>}
      {enrich.state.phase === "running" && (
        <Alert role="group" data-testid="enrich-running">
          <JobStatus state={
            enrich.state.job && enrich.state.job.attempts > 1 && enrich.state.job.last_error
              ? "A provider is slow. Retrying the metadata lookup…"
              : "Looking up metadata… This usually takes a few seconds."
          } />
        </Alert>
      )}
      {enrich.state.phase === "done" && (
        <Alert data-testid="enrich-done">
          {enrich.state.found > 0 ? `Found ${enrich.state.found} suggestion${enrich.state.found === 1 ? "" : "s"}. Review them below.` : "No suggestions were found for this title."}
          {enrich.state.rejected.map((p) => (
            <span key={p}>
              {" "}
              <KeyRejectedNotice provider={p} />
            </span>
          ))}
          {enrich.state.failures > enrich.state.rejected.length && " Some providers did not answer."}
        </Alert>
      )}
      {enrich.state.phase === "shared" && (
        <Alert data-testid="enrich-shared">
          Someone else is already looking up metadata for this title. Their suggestions will show up here; this list refreshes in a few seconds.
        </Alert>
      )}
      {enrich.state.phase === "error" && (
        <Alert variant={enrich.state.optional ? "info" : "danger"} data-testid="enrich-error">
          {enrich.state.notice ? <ProviderNoticeView notice={enrich.state.notice} /> : enrich.state.message}
        </Alert>
      )}
      {notice && <Alert data-testid="candidate-notice">{notice}</Alert>}

      {canWriteCatalog && works && works.length > 1 && (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${uid}-target`}>Apply search suggestions to</Label>
          <Select id={`${uid}-target`} value={chosen?.id ?? ""} onChange={(e) => setChosenWorkId(e.target.value)}>
            {works.map((w) => (
              <option key={w.id} value={w.id}>
                {w.title}
              </option>
            ))}
          </Select>
        </div>
      )}

      {search.kind === "open" && canWriteCatalog && (
        <MetadataSearchForm
          key={chosen?.id}
          seed={{ ...seed, creator: creator ?? "", year: year ? String(year) : "" }}
          onResults={(o) => {
            setResults(o);
            setNotice(null);
          }}
        />
      )}
      {results && (
        <div className="flex flex-col gap-2" data-testid="search-results">
          {results.warnings.map((w, i) => (
            <Alert key={`${w.code}-${i}`} variant="warning">
              {w.code === "PROVIDER_UNAVAILABLE" && w.details?.["reason"] === KEY_REJECTED && typeof w.details["provider"] === "string" ? (
                <KeyRejectedNotice provider={w.details["provider"]} />
              ) : (
                w.message
              )}
            </Alert>
          ))}
          <p className="text-sm text-muted-foreground">
            {searchResults.length === 0 ? "No matching suggestions left." : `${searchResults.length} result${searchResults.length === 1 ? "" : "s"}`} from{" "}
            {results.providers.map(providerName).join(", ") || "no provider"}.
          </p>
        </div>
      )}
      {searchResults.map((c) => (
        <CandidateCard
          key={c.id}
          candidate={c}
          target={target}
          canWrite={canWriteCatalog}
          onDecided={(message) => {
            setNotice(message);
            // The search answer is a snapshot: drop the decided candidate so it cannot be pressed again.
            setResults((r) => r && { ...r, candidates: r.candidates.filter((x) => x.id !== c.id) });
          }}
        />
      ))}

      {q.isPending ? (
        <p className="text-sm text-muted-foreground">Loading suggestions…</p>
      ) : open.length === 0 && searchResults.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No open suggestions. Metadata lookup is optional; your catalog works fine without it.
        </p>
      ) : (
        open.map((c) => <CandidateCard key={c.id} candidate={c} target={target} canWrite={canWriteCatalog} onDecided={setNotice} />)
      )}
      <p className="text-xs text-muted-foreground">
        Suggestions never change your catalog until you accept them. <Link className={tapLink} to="/about/data-sources">About data sources</Link>
      </p>
    </section>
  );
}
