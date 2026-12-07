import { queryKeys } from "@/lib/api/query-keys";
import { useQuery } from "@tanstack/react-query";
import { ai, type AiStatus } from "@/lib/api/ai";

/**
 * What the UI knows about AI. Anything that is not a clear "enabled" answer (still loading, an error,
 * AI off) means: render nothing AI-related.
 */
export function useAiStatus(): { status: AiStatus | undefined; enabled: boolean; usable: boolean } {
  const q = useQuery({ queryKey: queryKeys.aiStatus, queryFn: ai.status, staleTime: 60_000, retry: false });
  const status = q.data;
  return { status, enabled: status?.enabled === true, usable: status?.enabled === true && status.usable };
}
