import { useFormRequest } from "@/lib/form-request";
import { queryKeys } from "@/lib/api/query-keys";
import { useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, ok, type Schemas } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";

/* --------------------------------- MCP toggle --------------------------------- */

/** `mcp_enabled` (contract 8.24). Read-only when the environment variable sets it. */
export function McpToggle({ item }: { item: Schemas["BoolSetting"] }) {
  const request = useFormRequest();
  const { busy, error } = request;
  const qc = useQueryClient();
  const keys = useRef(new SubmissionKey());

  async function change(next: boolean) {
    request.begin();
    const body = { mcp_enabled: next, confirm_origin_change: false };
    try {
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      await qc.invalidateQueries({ queryKey: queryKeys.settings });
      request.succeed();
    } catch (e) {
      request.fail(e instanceof ApiError ? e.message : NETWORK_ERROR_MESSAGE);
    }
  }
  return (
    <div className="flex max-w-xl flex-col gap-2 rounded-md border bg-card p-3">
      {error && <Alert variant="danger">{error}</Alert>}
      <label className="flex min-h-11 items-start gap-3 text-sm">
        <input type="checkbox" className="mt-0.5 size-5 shrink-0 max-sm:size-11" checked={item.value} disabled={busy || item.read_only} onChange={(e) => void change(e.target.checked)} />
        <span>
          Let agents connect over MCP
          <span className="block text-xs text-muted-foreground">
            {item.read_only ? `Set by the ${item.env_var} environment variable, so it cannot be changed here.` : "Takes effect on the next request. Agents still need their own token."}
          </span>
        </span>
      </label>
    </div>
  );
}

