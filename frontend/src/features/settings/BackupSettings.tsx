import { useFormRequest } from "@/lib/form-request";
import { queryKeys } from "@/lib/api/query-keys";
import { useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, ok, type Schemas } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { CopyButton } from "./AgentsAdmin";

type BackupStatus = Schemas["BackupStatus"];
type BackupRun = Schemas["BackupRun"];

export const BACKUPS_KEY = queryKeys.backups;

const SCHEDULE_LABEL: Record<BackupStatus["schedule"], string> = {
  off: "Off (no scheduled backups)",
  hourly: "Every hour",
  daily: "Every day",
  weekly: "Every week",
};

const when = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString() : "—");

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

/** Where the schedule and retention come from, truthfully: the defaults, or the variables really set. */
function scheduleSource(s: BackupStatus): string {
  const change =
    "To change them, set BACKUP_SCHEDULE or BACKUP_RETENTION in the .env file in the install folder, then run ./slipcase restart.";
  const schedule = s.schedule_source === "env";
  const retention = s.retention_source === "env";
  if (!schedule && !retention) return `These are the defaults. ${change}`;
  if (schedule && retention) return `Both are set by BACKUP_SCHEDULE and BACKUP_RETENTION in the server's environment. ${change}`;
  return schedule
    ? `The schedule is set by BACKUP_SCHEDULE in the server's environment; how many to keep is the default. ${change}`
    : `How many to keep is set by BACKUP_RETENTION in the server's environment; the schedule is the default. ${change}`;
}

/** The specific reasons a warning carries (`details.warnings`: why pruning failed or was skipped,
 * for a bad `instance-id` the file and the fix), so the generic message is never all there is. */
function warningDetails(w: BackupStatus["warnings"][number]): string[] {
  const lines = w.details?.warnings;
  return Array.isArray(lines) ? lines.filter((l): l is string => typeof l === "string" && l !== "") : [];
}

function LastRun({ label, run }: { label: string; run: BackupRun }) {
  const r = run.result;
  return (
    <div className="rounded-md border bg-card p-3" data-testid={`backup-${label.toLowerCase().replace(/\s+/g, "-")}`}>
      <dt className="text-sm font-medium">{label}</dt>
      <dd className="text-sm">
        <time dateTime={run.finished_at ?? run.requested_at}>{when(run.finished_at ?? run.requested_at)}</time>
        {r && ` · ${formatBytes(r.size_bytes)} · ${r.image_files} photo files`}
      </dd>
      {r && <dd className="break-all font-mono text-xs text-muted-foreground">{r.name}</dd>}
      {r && (
        <dd className="mt-2 flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">
            SHA-256 of the whole archive. Keep a copy somewhere other than the backup location, and restore with{" "}
            <code>--expect-sha256</code>: the checks inside an archive detect damage, not deliberate changes.
          </span>
          <code className="select-all break-all font-mono" data-testid="backup-sha256">
            {r.sha256}
          </code>
          <CopyButton text={r.sha256} label="Copy SHA-256" />
        </dd>
      )}
      {run.error && <dd className="break-words text-xs text-danger">{run.error}</dd>}
    </div>
  );
}

/**
 * Settings → Backups (api-contract §15.1): the last backup, the schedule (read-only, from the
 * server's environment), the archives present, "Back up now" and the export downloads. The
 * Settings page is admin-only, so this section is too.
 */
export function BackupSettings() {
  const request = useFormRequest<string>();
  const { busy, error } = request;
  const queued = request.state.status === "saved" ? request.state.result : null;
  const qc = useQueryClient();
  const keys = useRef(new SubmissionKey());
  const q = useQuery({
    queryKey: BACKUPS_KEY,
    queryFn: () => ok(api.GET("/api/v1/admin/backups")),
    // poll while a backup is queued or running, so the result appears without a reload
    refetchInterval: (query) => (query.state.data?.active ? 3000 : false),
  });

  async function backUpNow() {
    request.begin();
    try {
      const res = await ok(api.POST("/api/v1/admin/backups", { headers: keys.current.for({}) }));
      keys.current.reset();
      request.succeed(res.created ? "Backup started. This page updates when it finishes." : "A backup is already running.");
      await qc.invalidateQueries({ queryKey: BACKUPS_KEY });
    } catch (e) {
      request.fail(e instanceof ApiError ? e.message : NETWORK_ERROR_MESSAGE);
    }
  }

  const s = q.data;
  return (
    <section className="flex flex-col gap-3" aria-labelledby="backups-heading" data-testid="backup-settings">
      <h2 id="backups-heading" className="text-lg font-medium">
        Backups
      </h2>
      <p className="text-sm text-muted-foreground">
        A backup archive holds the catalog, every photo and an export. Restoring one is done on the server with{" "}
        <code>slipcase-admin restore</code>.
      </p>
      {q.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.isError && <Alert variant="danger">Could not load the backup status.</Alert>}
      {error && <Alert variant="danger">{error}</Alert>}
      {queued && <Alert>{queued}</Alert>}
      {s && (
        <>
          {s.warnings.map((w) => (
            <Alert key={w.code} variant={w.code === "BACKUP_FAILED" ? "danger" : "warning"} data-code={w.code}>
              {w.message}
              {warningDetails(w).map((line) => (
                <span key={line} className="mt-1 block break-words" data-testid="backup-warning-detail">
                  {line}
                </span>
              ))}
            </Alert>
          ))}
          {s.active && (
            <Alert>
              {s.active.state === "RUNNING" ? "Backing up now…" : "A backup is queued."} Requested by {s.active.requested_by},{" "}
              {when(s.active.requested_at)}.
            </Alert>
          )}
          <dl className="grid max-w-xl gap-2">
            {s.last_success ? (
              <LastRun label="Last backup" run={s.last_success} />
            ) : (
              <div className="rounded-md border bg-card p-3">
                <dt className="text-sm font-medium">Last backup</dt>
                <dd className="text-sm">None yet</dd>
              </div>
            )}
            {s.last_failure && <LastRun label="Last failed backup" run={s.last_failure} />}
            <div className="rounded-md border bg-card p-3">
              <dt className="text-sm font-medium">Schedule</dt>
              <dd className="text-sm">
                {SCHEDULE_LABEL[s.schedule]}
                {s.next_due_at && ` · next about ${when(s.next_due_at)}`}
              </dd>
              <dd className="text-sm">
                Keeps the newest {s.retention} archive{s.retention === 1 ? "" : "s"} ({s.archive_count} now)
              </dd>
              <dd className="text-xs text-muted-foreground" data-testid="backup-schedule-source">
                {scheduleSource(s)}
              </dd>
            </div>
            <div className="rounded-md border bg-card p-3">
              <dt className="text-sm font-medium">Destination</dt>
              <dd className="break-all font-mono text-sm">{s.destination}</dd>
            </div>
          </dl>
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={() => void backUpNow()} disabled={busy || s.active !== null}>
              {busy ? "Starting…" : "Back up now"}
            </Button>
            <a className="inline-flex min-h-11 items-center text-sm underline" href="/api/v1/export?format=json" download>
              Download export (JSON)
            </a>
            <a className="inline-flex min-h-11 items-center text-sm underline" href="/api/v1/export?format=csv" download>
              Download export (CSV)
            </a>
          </div>
        </>
      )}
    </section>
  );
}
