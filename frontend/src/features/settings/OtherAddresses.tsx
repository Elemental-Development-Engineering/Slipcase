import { useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, ok, type Schemas } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";

type HostListSetting = Schemas["HostListSetting"];

/** A pasted URL ("https://nas.lan:8090/") becomes its host name; anything else is sent as typed. */
export function hostFromInput(raw: string): string {
  const text = raw.trim();
  if (!text.includes("://")) return text;
  try {
    return new URL(text).hostname || text;
  } catch {
    return text;
  }
}

function safeHost(url: string): string | null {
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return null;
  }
}

const PRIVATE_V4: [number, number][] = [
  // [network as a 32-bit number, prefix length]: the server's list (security.md §5).
  [0x0a000000, 8], // 10.0.0.0/8
  [0xac100000, 12], // 172.16.0.0/12
  [0xc0a80000, 16], // 192.168.0.0/16
  [0x64400000, 10], // 100.64.0.0/10 (Tailscale)
  [0xa9fe0000, 16], // 169.254.0.0/16
  [0x7f000000, 8], // 127.0.0.0/8
];

function privateIpLiteral(host: string): boolean {
  if (host.startsWith("[") && host.endsWith("]")) {
    // The browser writes IPv6 in its short form: fc00::/7, fe80::/10 and ::1. Anything else (v4-mapped
    // included) is judged "not always allowed", which only means the page asks before removing it.
    const inner = host.slice(1, -1);
    const first = inner.split(":")[0] ?? "";
    return inner === "::1" || (first.length === 4 && /^(f[cd]|fe[89ab])/.test(first));
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return false;
  // Canonical dotted quad only, like the server: no leading zeros, each part 0-255.
  if (m.slice(1).some((p) => String(Number(p)) !== p)) return false;
  const parts = m.slice(1).map(Number);
  if (parts.some((p) => p > 255)) return false;
  const ip = ((parts[0]! << 24) | (parts[1]! << 16) | (parts[2]! << 8) | parts[3]!) >>> 0;
  return PRIVATE_V4.some(([net, len]) => ip >>> (32 - len) === net >>> (32 - len));
}

/**
 * Whether the server accepts `host` without the Settings → Other addresses list: localhost, a private IP
 * address, the base URL's host, an `ALLOWED_HOSTS` entry or a valid `HTTPS_HOSTS` entry (security.md §5).
 * Removing such a name from the list locks nobody out.
 */
type HostContext = { baseHost: string | null; envHosts: string[]; httpsHosts: string[] };

/** A name as the server compares it (`normalize_host`): lower case, one trailing dot dropped. */
export function normalizeHost(host: string): string {
  const h = host.trim().toLowerCase();
  return h.endsWith(".") && !h.endsWith("..") ? h.slice(0, -1) : h;
}

export function alwaysAllowedHost(host: string, { baseHost, envHosts, httpsHosts }: HostContext): boolean {
  const h = normalizeHost(host);
  return (
    h === "localhost" ||
    // The server judges private IPs on the literal as sent, so "192.168.1.20." is not one.
    privateIpLiteral(host.trim().toLowerCase()) ||
    (baseHost !== null && h === normalizeHost(baseHost)) ||
    envHosts.some((e) => normalizeHost(e) === h) ||
    httpsHosts.some((e) => normalizeHost(e) === h)
  );
}

/** Removing the stored `entry` stops the page at `here` (the address bar's host) from loading. */
export function removalLocksOut(entry: string, here: string, ctx: HostContext): boolean {
  return normalizeHost(entry) === normalizeHost(here) && !alwaysAllowedHost(here, ctx);
}

/** First field-level message about `allowed_hosts` (any index), if the server sent one. */
function hostIssue(e: ApiError): string | undefined {
  const map = issuesToMap(e.fieldIssues);
  const key = Object.keys(map).find((k) => k === "allowed_hosts" || k.startsWith("allowed_hosts."));
  return key ? map[key] : undefined;
}

/**
 * Settings → Other addresses (`allowed_hosts`, security.md §5): extra names the app answers to.
 * The base URL, localhost and private IP addresses always work; `ALLOWED_HOSTS` entries are shown
 * read-only. Every change sends the whole stored list and applies from the next request.
 */
export function OtherAddresses({ item, baseUrl = null }: { item: HostListSetting; baseUrl?: string | null }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");
  const [fieldErr, setFieldErr] = useState<string | undefined>();
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The entry this page is using, waiting for "Remove it anyway".
  const [confirming, setConfirming] = useState<string | null>(null);
  const keys = useRef(new SubmissionKey());
  const here = window.location.hostname.toLowerCase();
  const baseHost = baseUrl ? safeHost(baseUrl) : null;
  const stored = item.value;
  const fromEnv = item.env_value.filter((h) => !stored.includes(h));
  const fromCert = item.https_hosts.filter((h) => !stored.includes(h) && !fromEnv.includes(h));

  async function save(next: string[], done: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    setFieldErr(undefined);
    setNotice(null);
    const body = { allowed_hosts: next, confirm_origin_change: false };
    try {
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      setNotice(done);
      await qc.invalidateQueries({ queryKey: ["settings"] });
      return true;
    } catch (e) {
      if (!(e instanceof ApiError)) {
        setError(NETWORK_ERROR_MESSAGE);
      } else if (e.code === "VALIDATION_FAILED" && hostIssue(e)) {
        keys.current.reset();
        setFieldErr(hostIssue(e));
      } else {
        setError(e.message);
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  const onAdd = async (e: FormEvent) => {
    e.preventDefault();
    const host = hostFromInput(draft);
    if (host === "") {
      setFieldErr("Enter an address.");
      return;
    }
    if ([...stored, ...item.env_value, ...item.https_hosts].includes(host.toLowerCase())) {
      setFieldErr("This address is already in the list.");
      return;
    }
    if (await save([...stored, host], `${host} added. It works from the next page load.`)) setDraft("");
  };

  const remove = (host: string) => {
    setConfirming(null);
    void save(
      stored.filter((h) => h !== host),
      `${host} removed.`,
    );
  };
  // Removing the address in the address bar locks this page out, unless the server accepts it anyway.
  const hostContext = { baseHost, envHosts: item.env_value, httpsHosts: item.https_hosts };
  const onRemove = (host: string) => (removalLocksOut(host, here, hostContext) ? setConfirming(host) : remove(host));

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <h3 className="text-base font-medium">Other addresses</h3>
      <p className="text-sm text-muted-foreground">
        Accession always answers at its base URL, at localhost and at local network addresses made of numbers, such as 192.168.1.20 or a
        Tailscale 100.x.y.z address, on any port. Add any other name people use to reach it, such as nas.local or a Tailscale name.
      </p>
      {error && <Alert variant="danger">{error}</Alert>}
      {notice && <Alert>{notice}</Alert>}
      {confirming && (
        <Alert variant="warning" data-testid="remove-current-host">
          <p className="font-medium">You are using {confirming} right now.</p>
          <p className="mt-1">
            Once it is removed, Accession stops working at this address, including this page.{" "}
            {baseUrl ? (
              <>
                Open it at <code className="break-all">{baseUrl}</code> or at a local network address made of numbers, such as 192.168.1.20.
              </>
            ) : (
              "Open it at a local network address made of numbers, such as 192.168.1.20."
            )}
          </p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button variant="danger" size="sm" disabled={busy} onClick={() => remove(confirming)}>
              Remove it anyway
            </Button>
            <Button variant="outline" size="sm" onClick={() => setConfirming(null)}>
              Keep it
            </Button>
          </div>
        </Alert>
      )}
      {stored.length + fromEnv.length + fromCert.length > 0 ? (
        <ul aria-label="Other addresses" className="flex flex-col gap-2">
          {fromEnv.map((host) => (
            <li key={`env-${host}`} className="flex min-h-11 flex-wrap items-center justify-between gap-2 rounded-md border bg-card px-3 py-2">
              <span className="break-all font-mono text-sm">{host}</span>
              <span className="text-xs text-muted-foreground">Set by the {item.env_var} environment variable (read-only)</span>
            </li>
          ))}
          {fromCert.map((host) => (
            <li key={`cert-${host}`} className="flex min-h-11 flex-wrap items-center justify-between gap-2 rounded-md border bg-card px-3 py-2">
              <span className="break-all font-mono text-sm">{host}</span>
              <span className="text-xs text-muted-foreground">
                Set by the HTTPS_HOSTS environment variable, the names in the secure address&apos;s certificate (read-only)
              </span>
            </li>
          ))}
          {stored.map((host) => (
            <li key={host} className="flex min-h-11 flex-wrap items-center justify-between gap-2 rounded-md border bg-card px-3 py-2">
              <span className="break-all font-mono text-sm">{host}</span>
              <Button variant="outline" size="sm" disabled={busy} aria-label={`Remove ${host}`} onClick={() => onRemove(host)}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm">No other addresses yet.</p>
      )}
      <form onSubmit={(e) => void onAdd(e)} className="flex flex-col gap-3" noValidate>
        <Field label="Add an address" error={fieldErr} hint="A host name or IP address, without http:// or a port.">
          {(p) => (
            <Input
              {...p}
              value={draft}
              onChange={(e) => {
                setDraft(e.target.value);
                setFieldErr(undefined);
              }}
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              inputMode="url"
              placeholder="for example nas.local"
            />
          )}
        </Field>
        <Button type="submit" variant="outline" disabled={busy} className="self-start">
          {busy ? "Saving…" : "Add address"}
        </Button>
      </form>
    </div>
  );
}
