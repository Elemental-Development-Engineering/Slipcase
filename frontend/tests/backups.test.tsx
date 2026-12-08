import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Schemas } from "@/lib/api/client";
import { formatBytes } from "@/features/settings/BackupSettings";
import { backupStatus, loggedIn, meBody, mockApi, openMore, renderApp } from "./helpers";

type Run = Schemas["BackupRun"];

const success: Run = {
  job_id: "0b000000-0000-4000-8000-000000000031",
  state: "SUCCEEDED",
  trigger: "manual",
  requested_by: "user:ada",
  requested_at: "2026-11-08T21:00:00.000Z",
  started_at: "2026-11-08T21:00:00.050Z",
  finished_at: "2026-11-08T21:00:03.410Z",
  result: {
    archive_id: "6c1f2a9e-0000-4000-8000-000000000001",
    name: "slipcase-backup-20261108T210000Z-6c1f2a9e.zip",
    destination: "/backups",
    created_at: "2026-11-08T21:00:00.061Z",
    size_bytes: 47_388_210,
    sha256: "b".repeat(64),
    schema_revision: "db006_proposals",
    counts: { works: 412 },
    image_files: 812,
    gate_seconds: 0.04,
    problems: [],
    pruned: [],
    shares_data_disk: false,
    warnings: [],
  },
  error: null,
};

const queuedJob = {
  id: "0b000000-0000-4000-8000-000000000032",
  type: "BACKUP_CREATE",
  state: "PENDING",
  payload: { trigger: "manual" },
  actor: { kind: "user", id: "u1", label: "user:ada" },
  attempts: 0,
  max_attempts: 3,
  run_after: "2026-11-08T22:00:00.000Z",
  claimed_at: null,
  lease_expires_at: null,
  last_error: null,
  result: null,
  dedupe_key: "backup",
  completed_at: null,
  created_at: "2026-11-08T22:00:00.000Z",
  updated_at: "2026-11-08T22:00:00.000Z",
};

describe("settings: backups", () => {
  it("shows the last backup, the read-only schedule, warnings and the export links", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/admin/backups": {
        body: backupStatus({
          last_success: success,
          next_due_at: "2026-11-09T21:00:00.000Z",
          archive_count: 1,
          shares_data_disk: true,
          warnings: [
            { code: "BACKUP_SHARES_DATA_DISK", message: "Backups are written to the same disk as the live data.", details: {} },
          ],
        }),
      },
    });
    renderApp("/settings?tab=backups");
    const section = await screen.findByTestId("backup-settings");
    const last = await within(section).findByTestId("backup-last-backup");
    expect(last).toHaveTextContent("45 MB");
    expect(last).toHaveTextContent("812 photo files");
    expect(last).toHaveTextContent("slipcase-backup-20261108T210000Z-6c1f2a9e.zip");
    expect(within(last).getByTestId("backup-sha256")).toHaveTextContent("b".repeat(64));
    expect(within(last).getByRole("button", { name: "Copy SHA-256" })).toBeInTheDocument();
    expect(last).toHaveTextContent("--expect-sha256");
    expect(within(section).getByText(/Every day/)).toBeInTheDocument();
    expect(within(section).getByText(/Keeps the newest 7 archives \(1 now\)/)).toBeInTheDocument();
    // Nothing is set in the environment here: say these are the defaults and where to change them.
    const source = within(section).getByTestId("backup-schedule-source");
    expect(source).toHaveTextContent("These are the defaults.");
    expect(source).toHaveTextContent("BACKUP_SCHEDULE or BACKUP_RETENTION in the .env file in the install folder");
    expect(source).not.toHaveTextContent("Set by the server");
    expect(within(section).getByText("Backups are written to the same disk as the live data.")).toHaveAttribute("data-code", "BACKUP_SHARES_DATA_DISK");
    expect(within(section).getByRole("link", { name: "Download export (JSON)" })).toHaveAttribute("href", "/api/v1/export?format=json");
    expect(within(section).getByRole("link", { name: "Download export (CSV)" })).toHaveAttribute("href", "/api/v1/export?format=csv");
  });

  it("names only the variables the environment really sets", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/admin/backups": { body: backupStatus({ schedule: "weekly", schedule_source: "env" }) } });
    renderApp("/settings?tab=backups");
    const source = await screen.findByTestId("backup-schedule-source");
    expect(source).toHaveTextContent("The schedule is set by BACKUP_SCHEDULE in the server's environment; how many to keep is the default.");
    expect(source).toHaveTextContent(".env file in the install folder");
  });

  it("shows why pruning was skipped: a bad instance-id names the file and what to do", async () => {
    const reason =
      "retention pruning skipped: /data/instance-id does not hold an instance id; with the app stopped, delete it so a new one is made at the next backup. This archive has no instance id, so it is never pruned either.";
    mockApi({
      ...loggedIn,
      "GET /api/v1/admin/backups": {
        body: backupStatus({
          last_success: success,
          warnings: [
            {
              code: "BACKUP_PRUNE_FAILED",
              message: "The last backup was written, but deleting old archives failed or was skipped.",
              details: { warnings: [reason] },
            },
          ],
        }),
      },
    });
    renderApp("/settings?tab=backups");
    const section = await screen.findByTestId("backup-settings");
    const alert = await within(section).findByText(/deleting old archives failed or was skipped/);
    expect(alert.closest("[data-code]")).toHaveAttribute("data-code", "BACKUP_PRUNE_FAILED");
    const detail = within(section).getByTestId("backup-warning-detail");
    expect(detail).toHaveTextContent("/data/instance-id does not hold an instance id");
    expect(detail).toHaveTextContent("delete it so a new one is made");
  });

  it("Back up now posts with CSRF and an idempotency key, then shows the running backup", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/admin/backups": { status: 202, body: { job: queuedJob, created: true, plan: null, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings?tab=backups");
    const section = await screen.findByTestId("backup-settings");
    expect(await within(section).findByText("None yet")).toBeInTheDocument();
    api.set("GET /api/v1/admin/backups", {
      body: backupStatus({ active: { ...success, job_id: queuedJob.id, state: "PENDING", started_at: null, finished_at: null, result: null } }),
    });
    await user.click(within(section).getByRole("button", { name: "Back up now" }));
    expect(await within(section).findByText(/Backup started/)).toBeInTheDocument();
    expect(await within(section).findByText(/A backup is queued/)).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: "Back up now" })).toBeDisabled();
    const post = api.callsTo("POST /api/v1/admin/backups")[0]!;
    expect(post.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(post.headers.get("Idempotency-Key")).toBeTruthy();
    expect(post.query.get("dry_run")).toBeNull();
  });

  it("says when a backup was already running, and shows a failure", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/admin/backups": {
        body: backupStatus({
          last_failure: { ...success, state: "FAILED", result: null, error: "backup failed: disk_full: the backup destination or the data volume is full" },
          warnings: [{ code: "BACKUP_FAILED", message: "The most recent backup failed.", details: { reason: "disk_full" } }],
        }),
      },
      "POST /api/v1/admin/backups": { status: 202, body: { job: queuedJob, created: false, plan: null, warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings?tab=backups");
    const section = await screen.findByTestId("backup-settings");
    expect(await within(section).findByRole("alert")).toHaveTextContent("The most recent backup failed.");
    expect(within(section).getByTestId("backup-last-failed-backup")).toHaveTextContent("disk_full");
    await user.click(within(section).getByRole("button", { name: "Back up now" }));
    expect(await within(section).findByText("A backup is already running.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/admin/backups")).toHaveLength(1);
  });

  it("is not shown to non-admins (Settings is admin-only)", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: { ...meBody, user: { ...meBody.user, role: "editor" } } },
      "GET /api/v1/search": { body: { items: [], total: 0, limit: 50, offset: 0 } },
    });
    renderApp("/settings?tab=backups");
    expect(await screen.findByRole("searchbox")).toBeInTheDocument();
    await openMore(userEvent.setup());
    expect(screen.queryByRole("button", { name: "Back up now" })).not.toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/admin/backups")).toHaveLength(0);
  });

  it("formats sizes", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.0 KB");
    expect(formatBytes(47_388_210)).toBe("45 MB");
  });
});
