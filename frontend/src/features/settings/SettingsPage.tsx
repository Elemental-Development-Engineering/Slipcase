import { useFormRequest } from "@/lib/form-request";
import { queryKeys } from "@/lib/api/query-keys";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, ok, type Schemas } from "@/lib/api/client";
import { useRouteTabs } from "@/components/ui/route-tabs";
import { DisplayControls } from "@/components/DisplaySheet";
import { Alert, LiveStatus } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { AiSettings } from "@/features/ai/AiSettings";
import { BackupSettings } from "./BackupSettings";
import { McpToggle } from "./CatalogAdmin";
import { OtherAddresses } from "./OtherAddresses";
import { ProviderSources } from "./ProviderSources";

type StringSetting = Schemas["StringSetting"];

const SOURCE_LABEL: Record<StringSetting["source"], string> = {
  env: "Set by environment variable (read-only)",
  database: "Saved in Settings",
  default: "Default",
  unset: "Not set",
};

function BaseUrlForm({ item }: { item: StringSetting | undefined }) {
  const request = useFormRequest<void, "origin">();
  const { busy, error } = request;
  const fieldErr = request.fields.base_url;
  const needsConfirm = request.state.status === "confirm";
  const saved = request.state.status === "saved";
  const qc = useQueryClient();
  const current = typeof item?.value === "string" ? item.value : "";
  const [value, setValue] = useState(current || window.location.origin);
  const keys = useRef(new SubmissionKey());
  const readOnly = item?.read_only ?? false;

  async function submit(confirm: boolean) {
    request.begin();
    try {
      const v = value.trim();
      const body = { base_url: v === "" ? null : v, confirm_origin_change: confirm };
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      request.succeed();
      await qc.invalidateQueries({ queryKey: queryKeys.settings });
    } catch (e) {
      if (!(e instanceof ApiError)) {
        request.fail(NETWORK_ERROR_MESSAGE);
        return;
      }
      if (e.code === "VALIDATION_FAILED" && e.details["reason"] === "base_url_origin_mismatch") {
        request.confirm("origin");
      } else if (e.code === "VALIDATION_FAILED") {
        const map = issuesToMap(e.fieldIssues);
        request.fail(map.base_url ? null : e.message, map);
      } else {
        request.fail(e.message);
      }
    }
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submit(false);
  };

  return (
    <form onSubmit={onSubmit} className="flex max-w-xl flex-col gap-4" noValidate>
      {error && <Alert variant="danger">{error}</Alert>}
      <LiveStatus message={saved ? "Base URL saved." : null} />
      <Field
        label="Base URL"
        error={fieldErr}
        hint={item ? SOURCE_LABEL[item.source] : "The address people use to reach this server."}
      >
        {(p) => (
          <Input
            {...p}
            type="url"
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              request.reset();
            }}
            readOnly={readOnly}
            disabled={readOnly || busy}
            placeholder="https://catalog.example.lan"
          />
        )}
      </Field>
      {needsConfirm && (
        <Alert variant="warning">
          <p className="font-medium">This address is different from the one you are using now.</p>
          <p className="mt-1">
            You are at <code>{window.location.origin}</code>. If <code>{value}</code> is wrong, you may lose access from other devices
            until it is fixed with <code>slipcase-admin set-base-url</code>.
          </p>
          <Button type="button" className="mt-2" variant="danger" size="sm" disabled={busy} onClick={() => void submit(true)}>
            Save it anyway
          </Button>
        </Alert>
      )}
      {!readOnly && !needsConfirm && (
        <Button type="submit" disabled={busy} className="self-start">
          {busy ? "Saving…" : "Save base URL"}
        </Button>
      )}
    </form>
  );
}

/** The household time zone (dates such as "today" in activity). Read-only when TZ is set. */
function TimezoneForm({ item }: { item: StringSetting }) {
  const request = useFormRequest();
  const { busy, error } = request;
  const saved = request.state.status === "saved";
  const fieldErr = request.fields.timezone;
  const qc = useQueryClient();
  const [value, setValue] = useState(item.value ?? "");
  const keys = useRef(new SubmissionKey());
  const readOnly = item.read_only;

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    request.begin();
    try {
      const body = { timezone: value.trim(), confirm_origin_change: false };
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      request.succeed();
      await qc.invalidateQueries({ queryKey: queryKeys.settings });
    } catch (err) {
      if (!(err instanceof ApiError)) {
        request.fail(NETWORK_ERROR_MESSAGE);
        return;
      }
      keys.current.reset();
      const map = issuesToMap(err.fieldIssues);
      request.fail(map.timezone ? null : err.message, map);
    }
  }

  const hint = readOnly
    ? `Set by the ${item.env_var} environment variable, so it cannot be changed here.`
    : "An IANA time zone name such as Europe/Berlin. Used for dates such as today's reading activity.";
  return (
    <form onSubmit={onSubmit} className="flex max-w-xl flex-col gap-4" noValidate>
      {error && <Alert variant="danger">{error}</Alert>}
      <LiveStatus message={saved ? "Time zone saved." : null} />
      <Field label="Time zone" error={fieldErr} hint={hint}>
        {(p) => (
          <Input
            {...p}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              request.reset();
            }}
            readOnly={readOnly}
            disabled={readOnly || busy}
            autoComplete="off"
            spellCheck={false}
            placeholder="Europe/Berlin"
          />
        )}
      </Field>
      {!readOnly && (
        <Button type="submit" disabled={busy} className="self-start">
          {busy ? "Saving…" : "Save time zone"}
        </Button>
      )}
    </form>
  );
}

const TABS = [
  { id: "general", label: "General" },
  { id: "people", label: "People & Agents" },
  { id: "metadata", label: "Metadata & AI" },
  { id: "backups", label: "Backups" },
  { id: "display", label: "Display" },
] as const;
const TAB_IDS = TABS.map(({ id }) => id);
const card = "flex min-w-0 flex-col gap-3 rounded-2xl border bg-card p-4";
const settingsLink = "inline-flex min-h-11 min-w-11 items-center self-start text-sm underline";

export function SettingsPage() {
  const q = useQuery({ queryKey: queryKeys.settings, queryFn: () => ok(api.GET("/api/v1/settings")) });
  const { hash } = useLocation();
  const metadataAnchor = hash === "#metadata-sources";
  const tabs = useRouteTabs(TAB_IDS, "general", metadataAnchor ? "metadata" : undefined);
  const loaded = Boolean(q.data);
  // Provider-key notices link straight to this section.
  useEffect(() => {
    if (loaded && metadataAnchor) document.getElementById("metadata-sources")?.scrollIntoView?.({ block: "start" });
  }, [loaded, metadataAnchor]);
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  // A refused address is explained app-wide (HostNotAllowedNotice); no second, vaguer error here.
  if (q.error instanceof ApiError && q.error.code === "HOST_NOT_ALLOWED") return null;
  if (q.isError || !q.data) return <Alert variant="danger">Could not load settings.</Alert>;

  const { base_url: baseUrl, allowed_hosts: allowedHosts, timezone, mcp_enabled: mcpEnabled, providers, ai } = q.data;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <h1 className="font-serif text-2xl">Settings</h1>
      {tabs.navigation(TABS, "Settings categories")}
      {tabs.panel("general", <div className="flex flex-col gap-4">
        {!baseUrl.value && (
          <Alert variant="warning">
            No base URL is configured. Save one below so links and the host allowlist use the right address.
          </Alert>
        )}
        <section className={card}>
          <h2 className="font-serif text-xl">Address</h2>
          <BaseUrlForm item={baseUrl} />
          <OtherAddresses item={allowedHosts} baseUrl={typeof baseUrl.value === "string" ? baseUrl.value : null} />
        </section>
        <section className={card}>
          <h2 className="font-serif text-xl">Time zone</h2>
          <TimezoneForm item={timezone} />
        </section>
      </div>)}
      {tabs.panel("people", <div className="flex flex-col gap-4">
        <section className={card}>
          <h2 className="font-serif text-xl">People and accounts</h2>
          <p className="text-sm text-muted-foreground">Reading profiles, logins, roles and who may see whose activity.</p>
          <Link className={settingsLink} to="/settings/people">Manage people and accounts</Link>
        </section>
        <section className={card}>
          <h2 className="font-serif text-xl">Agents</h2>
          <McpToggle item={mcpEnabled} />
          <Link className={settingsLink} to="/settings/agents">Manage agents and tokens</Link>
        </section>
      </div>)}
      {tabs.panel("metadata", <div className="flex flex-col gap-4">
        <section id="metadata-sources" className={`${card} scroll-mt-16`}>
          <h2 className="font-serif text-xl">Metadata sources</h2>
          <ProviderSources providers={providers} />
          <Link className={settingsLink} to="/about/data-sources">About data sources</Link>
        </section>
        <div className={card}><AiSettings ai={ai} /></div>
      </div>)}
      {tabs.panel("backups", <div className={card}><BackupSettings /></div>)}
      {tabs.panel("display", <section className={card}>
        <h2 className="font-serif text-xl">Display preferences</h2>
        <DisplayControls />
      </section>)}
    </div>
  );
}
