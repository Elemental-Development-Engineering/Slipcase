import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, ok, type Schemas } from "@/lib/api/client";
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
  const qc = useQueryClient();
  const current = typeof item?.value === "string" ? item.value : "";
  const [value, setValue] = useState(current || window.location.origin);
  const [needsConfirm, setNeedsConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [fieldErr, setFieldErr] = useState<string | undefined>();
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const keys = useRef(new SubmissionKey());
  const readOnly = item?.read_only ?? false;

  async function submit(confirm: boolean) {
    setBusy(true);
    setError(null);
    setFieldErr(undefined);
    setSaved(false);
    try {
      const v = value.trim();
      const body = { base_url: v === "" ? null : v, confirm_origin_change: confirm };
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      setNeedsConfirm(false);
      setSaved(true);
      await qc.invalidateQueries({ queryKey: ["settings"] });
    } catch (e) {
      if (!(e instanceof ApiError)) {
        setError(NETWORK_ERROR_MESSAGE);
        return;
      }
      if (e.code === "VALIDATION_FAILED" && e.details["reason"] === "base_url_origin_mismatch") {
        setNeedsConfirm(true);
      } else if (e.code === "VALIDATION_FAILED") {
        setNeedsConfirm(false);
        const map = issuesToMap(e.fieldIssues);
        setFieldErr(map["base_url"]);
        if (!map["base_url"]) setError(e.message);
      } else {
        setError(e.message);
      }
    } finally {
      setBusy(false);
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
              setNeedsConfirm(false);
            }}
            readOnly={readOnly}
            disabled={readOnly}
            placeholder="https://catalog.example.lan"
          />
        )}
      </Field>
      {needsConfirm && (
        <Alert variant="warning">
          <p className="font-medium">This address is different from the one you are using now.</p>
          <p className="mt-1">
            You are at <code>{window.location.origin}</code>. If <code>{value}</code> is wrong, you may lose access from other devices
            until it is fixed with <code>accession-admin set-base-url</code>.
          </p>
          <Button className="mt-2" variant="danger" size="sm" disabled={busy} onClick={() => void submit(true)}>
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
  const qc = useQueryClient();
  const [value, setValue] = useState(item.value ?? "");
  const [error, setError] = useState<string | null>(null);
  const [fieldErr, setFieldErr] = useState<string | undefined>();
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const keys = useRef(new SubmissionKey());
  const readOnly = item.read_only;

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setFieldErr(undefined);
    setSaved(false);
    try {
      const body = { timezone: value.trim(), confirm_origin_change: false };
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      setSaved(true);
      await qc.invalidateQueries({ queryKey: ["settings"] });
    } catch (err) {
      if (!(err instanceof ApiError)) {
        setError(NETWORK_ERROR_MESSAGE);
        return;
      }
      keys.current.reset();
      const map = issuesToMap(err.fieldIssues);
      setFieldErr(map["timezone"]);
      if (!map["timezone"]) setError(err.message);
    } finally {
      setBusy(false);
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
              setSaved(false);
            }}
            readOnly={readOnly}
            disabled={readOnly}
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

export function SettingsPage() {
  const q = useQuery({ queryKey: ["settings"], queryFn: () => ok(api.GET("/api/v1/settings")) });
  const { hash } = useLocation();
  const loaded = Boolean(q.data);
  // A link such as /settings#metadata-sources (from a refused-key message) lands on that section.
  useEffect(() => {
    if (!loaded || !hash) return;
    document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView?.({ block: "start" });
  }, [loaded, hash]);
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  // A refused address is explained app-wide (HostNotAllowedNotice); no second, vaguer error here.
  if (q.error instanceof ApiError && q.error.code === "HOST_NOT_ALLOWED") return null;
  if (q.isError || !q.data) return <Alert variant="danger">Could not load settings.</Alert>;

  const baseUrl = q.data.base_url;
  return (
    <div className="flex flex-col gap-8">
      <h1 className="font-serif text-2xl">Settings</h1>
      {!baseUrl.value && (
        <Alert variant="warning">
          No base URL is configured. Save one below so links and the host allowlist use the right address.
        </Alert>
      )}
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Address</h2>
        <BaseUrlForm item={baseUrl} />
        <OtherAddresses item={q.data.allowed_hosts} baseUrl={typeof baseUrl.value === "string" ? baseUrl.value : null} />
      </section>
      <section className="flex flex-col gap-2">
        <h2 className="text-lg font-medium">People and accounts</h2>
        <p className="text-sm text-muted-foreground">Reading profiles, logins, roles and who may see whose activity.</p>
        <Link className="inline-flex min-h-11 items-center self-start text-sm underline" to="/settings/people">
          Manage people and accounts
        </Link>
      </section>
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Agents</h2>
        <McpToggle item={q.data.mcp_enabled} />
        <Link className="inline-flex min-h-11 items-center self-start text-sm underline" to="/settings/agents">
          Manage agents and tokens
        </Link>
      </section>
      <section id="metadata-sources" className="flex scroll-mt-4 flex-col gap-2">
        <h2 className="text-lg font-medium">Metadata sources</h2>
        <ProviderSources providers={q.data.providers} />
        <Link className="inline-flex min-h-11 items-center self-start text-sm underline" to="/about/data-sources">
          About data sources
        </Link>
      </section>
      <AiSettings ai={q.data.ai} />
      <BackupSettings />
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Time zone</h2>
        <TimezoneForm item={q.data.timezone} />
      </section>
    </div>
  );
}
