import { Alert } from "@/components/ui/alert";
import type { AiSetting } from "@/lib/api/ai";
import { UNUSABLE_REASONS } from "./ai-model";

const yes = (b: boolean) => (b ? "Yes" : "No");

/**
 * Settings: the AI configuration, read-only (it comes from the server's environment; the key is
 * never shown). With AI off this is a single line.
 */
export function AiSettings({ ai }: { ai: AiSetting }) {
  if (!ai.enabled) {
    return (
      <section className="flex flex-col gap-2" aria-label="AI assistance" data-testid="ai-settings">
        <h2 className="text-lg font-medium">AI assistance</h2>
        <p className="text-sm text-muted-foreground">Off. Set by the server&apos;s environment (AI_ENABLED); nothing is sent to an AI model.</p>
      </section>
    );
  }
  const rows: [string, string][] = [
    ["Enabled", "Yes"],
    ["Usable now", ai.usable ? "Yes" : `No: ${(ai.reason && UNUSABLE_REASONS[ai.reason]) || "not ready"}`],
    ["Endpoint host", ai.endpoint_host ? `${ai.endpoint_scheme ?? ""}://${ai.endpoint_host}${ai.endpoint_port ? `:${ai.endpoint_port}` : ""}`.replace(/^:\/\//, "") : "not set"],
    ["Model", ai.model ?? "not set"],
    ["Key set", yes(ai.api_key_configured)],
    ["Photos", ai.image_transfer === "confirm" ? "May be sent, one at a time, after you confirm" : "Never sent (text descriptions only)"],
  ];
  return (
    <section className="flex flex-col gap-3" aria-label="AI assistance" data-testid="ai-settings">
      <h2 className="text-lg font-medium">AI assistance</h2>
      <p className="text-sm text-muted-foreground">Read-only: set by the server&apos;s environment, never by this page. The key is never shown.</p>
      {ai.warnings.map((w) => (
        <Alert key={w.code} variant="warning" data-code={w.code}>
          {w.message}
        </Alert>
      ))}
      <dl className="grid max-w-xl gap-2">
        {rows.map(([k, v]) => (
          <div key={k} className="rounded-md border bg-card p-3">
            <dt className="text-sm font-medium">{k}</dt>
            <dd className="break-words text-sm">{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
