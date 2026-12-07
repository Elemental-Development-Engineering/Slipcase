import { queryKeys } from "@/lib/api/query-keys";
import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { metadata, type Job } from "@/lib/api/metadata";
import { providerNotice, providerNoticeText, rejectedByJobError, rejectedProviders, type ProviderNotice } from "./provider-errors";

/**
 * Poll schedule (ms): starts at `base`, grows by 1.5x up to `cap`, gives up after `maxMs`.
 * `sharedRefresh`: wait before refreshing the candidates when the Work's active lookup belongs to
 * someone else and cannot be read. Mutable for tests.
 */
export const POLL = { base: 1000, cap: 8000, maxMs: 120_000, sharedRefresh: 5000 };

export const nextDelay = (attempt: number): number => Math.min(POLL.cap, Math.round(POLL.base * 1.5 ** attempt));

export type EnrichState =
  | { phase: "idle" }
  | { phase: "queuing" }
  | { phase: "running"; job: Job | null }
  /** `rejected`: providers that refused their API key (the others may still have answered). */
  | { phase: "done"; found: number; failures: number; rejected: string[] }
  /** The Work already had an active lookup queued by another user or agent, whose job we cannot read. */
  | { phase: "shared" }
  /** `notice`: the reason has a fix in Settings (a refused key, nothing switched on); shown with a link. */
  | { phase: "error"; message: string; optional?: boolean; notice?: ProviderNotice };

/** Message for a 503 / 429 from a provider-backed route. Enrichment is optional: editing is never blocked. */
export function providerUnavailableMessage(e: ApiError): string {
  if (e.status === 429) return `Too many lookups just now. Try again${e.retryAfter ? ` in about ${e.retryAfter} seconds` : " in a minute"}.`;
  if (e.status === 503 && e.code === "MAINTENANCE_IN_PROGRESS") return "The server is in maintenance. Try again shortly.";
  const notice = providerNotice(e.details);
  if (notice) return providerNoticeText(notice);
  return `The metadata provider did not answer${e.retryAfter ? `; try again in about ${e.retryAfter} seconds` : ""}. You can keep editing by hand.`;
}

/** Queue a METADATA_FETCH job for a Work, poll it with backoff, then refresh the candidate list. */
export function useEnrich(workId: string) {
  const qc = useQueryClient();
  const [state, setState] = useReducer((_: EnrichState, next: EnrichState) => next, { phase: "idle" });
  const alive = useRef(true);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const run = useRef(0);
  const keys = useRef(new SubmissionKey());
  const [previousWork, setPreviousWork] = useState(workId);
  if (workId !== previousWork) {
    setPreviousWork(workId);
    setState({ phase: "idle" });
  }
  useEffect(() => {
    run.current++;
    alive.current = true;
    keys.current.reset();
    return () => {
      alive.current = false;
      if (timer.current) clearTimeout(timer.current);
    };
  }, [workId]);

  const start = useCallback(async () => {
    const mine = ++run.current;
    const current = () => alive.current && run.current === mine;
    if (timer.current) clearTimeout(timer.current);
    setState({ phase: "queuing" });
    let job: Job;
    let shared = false;
    try {
      const res = await metadata.enrich(workId, keys.current.for(workId));
      if (!current()) return;
      keys.current.reset();
      job = res.job;
      // `created: false`: an active job for this Work already existed, possibly queued by someone else.
      shared = res.created === false;
    } catch (e) {
      if (!current()) return;
      if (e instanceof ApiError) {
        if (e.status < 500 && e.status !== 429) keys.current.reset();
        if (e.status === 503 || e.status === 429) {
          const notice = e.status === 503 ? providerNotice(e.details) : null;
          return setState({ phase: "error", message: providerUnavailableMessage(e), optional: true, ...(notice && { notice }) });
        }
        return setState({ phase: "error", message: e.hint ? `${e.message} ${e.hint}` : e.message });
      }
      return setState({ phase: "error", message: NETWORK_ERROR_MESSAGE });
    }
    if (!current()) return;
    const began = Date.now();
    let attempt = 0;
    const finish = async (j: Job) => {
      await qc.invalidateQueries({ queryKey: queryKeys.candidates.all });
      if (!current()) return;
      if (j.state === "SUCCEEDED") {
        const result = (j.result ?? {}) as { candidate_ids?: unknown[]; failures?: { provider?: unknown; reason?: unknown }[] };
        const failures = result.failures ?? [];
        setState({ phase: "done", found: result.candidate_ids?.length ?? 0, failures: failures.length, rejected: rejectedProviders(failures) });
        return;
      }
      // A refused API key fails the job at once (retrying cannot help): say so, with the fix.
      const rejected = j.state === "FAILED" ? rejectedByJobError(j.last_error) : null;
      if (rejected) {
        const notice: ProviderNotice = { kind: "key_rejected", provider: rejected };
        setState({ phase: "error", message: providerNoticeText(notice), optional: true, notice });
      } else {
        setState({ phase: "error", message: `The lookup ${j.state === "CANCELLED" ? "was cancelled" : "failed"}${j.last_error ? `: ${j.last_error}` : "."} You can keep editing by hand.`, optional: true });
      }
    };
    const poll = async () => {
      if (!current()) return;
      try {
        job = await metadata.getJob(job.id);
      } catch (e) {
        if (!current()) return;
        if (e instanceof ApiError && e.status === 404 && shared) {
          // A job this actor cannot read (contract 11.5: its own actor, an admin, or catalog:write
          // on the Work; or it is gone), typically another actor's. Their lookup stages candidates for this Work all the same, so refresh the list a little later.
          setState({ phase: "shared" });
          timer.current = setTimeout(() => {
            if (current()) void qc.invalidateQueries({ queryKey: queryKeys.candidates.all });
          }, POLL.sharedRefresh);
          return;
        }
        if (e instanceof ApiError && e.status !== 429 && e.status < 500) return setState({ phase: "error", message: e.message });
        // Transient: keep polling within the time budget.
      }
      if (!current()) return;
      if (job.state === "SUCCEEDED" || job.state === "FAILED" || job.state === "CANCELLED") return void finish(job);
      if (Date.now() - began > POLL.maxMs) {
        return setState({ phase: "error", message: "The lookup is taking longer than expected. It keeps running in the background; reopen this page later to see suggestions.", optional: true });
      }
      setState({ phase: "running", job });
      timer.current = setTimeout(() => void poll(), nextDelay(attempt++));
    };
    setState({ phase: "running", job });
    if (job.state === "SUCCEEDED" || job.state === "FAILED" || job.state === "CANCELLED") return void finish(job);
    timer.current = setTimeout(() => void poll(), nextDelay(attempt++));
  }, [workId, qc]);

  return { state, start };
}
