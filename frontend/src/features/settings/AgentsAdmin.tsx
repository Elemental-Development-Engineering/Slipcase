import { useFormRequest } from "@/lib/form-request";
import { useDecisionDialog } from "@/components/use-decision-dialog";
import { queryKeys } from "@/lib/api/query-keys";
import { useIdempotentMutation } from "@/lib/api/use-idempotent-mutation";
import { useId, useReducer, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { agentsApi, type AgentToken, type AgentTokenCreate, type AgentTokenPatch, type AgentTokenStatus } from "@/lib/api/agents";
import { activityApi, type Permission, type PersonView, type Role, type UserView } from "@/lib/api/activity";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { tapLink } from "@/lib/utils";

/*
 * Settings -> Agents (M6-07; api-contract 8.10, ADR-0011 section 6). A token's secret is shown once,
 * held only in component state (never browser storage, the URL or router state) and dropped when
 * the admin presses "Done" or leaves the page. Snippets come from the server and never contain it.
 */

const TOKENS_KEY = queryKeys.tokens;
const PEOPLE_KEY = queryKeys.people.admin;
const USERS_KEY = queryKeys.users;

type Scope = "catalog:read" | "activity:read" | "catalog:write" | "activity:write" | "images:write" | "proposals:write";

const SCOPES: { scope: Scope; kind: "read" | "write"; label: string; hint: string }[] = [
  { scope: "catalog:read", kind: "read", label: "Read the catalog", hint: "Search and look up titles, editions and copies. Start with this alone." },
  { scope: "activity:read", kind: "read", label: "Read reading and viewing history", hint: "Only for the people chosen in the next step." },
  { scope: "proposals:write", kind: "write", label: "Suggest changes for review", hint: "Changes wait until a person approves them." },
  { scope: "catalog:write", kind: "write", label: "Change the catalog", hint: "Add and edit titles, editions and copies directly." },
  { scope: "activity:write", kind: "write", label: "Log reading and viewing", hint: "Only for people set to “View and log”." },
  { scope: "images:write", kind: "write", label: "Add and change photos", hint: "Upload, reorder and delete photos." },
];
const SCOPE_ORDER: Scope[] = ["catalog:read", "catalog:write", "activity:read", "activity:write", "images:write", "proposals:write"];
const scopeLabel = (s: string) => SCOPES.find((x) => x.scope === s)?.label ?? s;
const isWrite = (s: string) => SCOPES.find((x) => x.scope === s)?.kind === "write";

const VIEWER_CAPS: Scope[] = ["catalog:read", "activity:read", "activity:write"];
/** Role capabilities the token may draw from (admin and proposals:approve are never grantable). */
function sponsorCaps(role: Role | undefined): Set<Scope> {
  if (!role) return new Set();
  return new Set(role === "viewer" ? VIEWER_CAPS : SOURCE_ALL);
}
const SOURCE_ALL: Scope[] = SCOPES.map((s) => s.scope);

type Choice = "none" | Permission;
/** The most a token sponsored by `user` may hold on each person (admins: edit on everyone). */
function sponsorAccess(user: UserView | undefined, people: PersonView[]): Record<string, Choice> {
  const out: Record<string, Choice> = {};
  for (const p of people) out[p.id] = user?.role === "admin" ? "edit" : "none";
  if (user && user.role !== "admin") for (const g of user.person_access) out[g.person_id] = g.permission;
  return out;
}
const allows = (held: Choice | undefined, want: Choice) => want === "none" || held === "edit" || (held === "view" && want === "view");

const STATUS: Record<AgentTokenStatus, { label: string; className: string }> = {
  ACTIVE: { label: "Active", className: "bg-muted" },
  REVOKED: { label: "Revoked", className: "bg-danger-bg text-danger" },
  EXPIRED: { label: "Expired", className: "bg-warn-bg" },
  NEEDS_ROTATION: { label: "Needs rotation", className: "bg-warn-bg" },
  SPONSOR_DISABLED: { label: "Sponsor disabled", className: "bg-warn-bg" },
};
const when = (iso: string | null | undefined, never = "Never") => (iso ? new Date(iso).toLocaleString() : never);

function StatusBadge({ status }: { status: AgentTokenStatus }) {
  const s = STATUS[status];
  return <span className={`rounded px-1.5 py-0.5 text-xs font-normal ${s.className}`}>{s.label}</span>;
}

async function refreshTokens(qc: QueryClient, id?: string) {
  await Promise.all([qc.invalidateQueries({ queryKey: TOKENS_KEY }), id ? qc.invalidateQueries({ queryKey: queryKeys.token.detail(id) }) : null]);
}

interface Failure {
  message: string | null;
  fields: Record<string, string>;
}

function toFailure(e: unknown): Failure {
  if (!(e instanceof ApiError)) return { message: NETWORK_ERROR_MESSAGE, fields: {} };
  if (e.code === "VALIDATION_FAILED" && e.fieldIssues.length) return { message: null, fields: issuesToMap(e.fieldIssues) };
  return { message: e.hint ? `${e.message} ${e.hint}` : e.message, fields: {} };
}

function FailureAlert({ failure }: { failure: Failure | null }) {
  if (!failure) return null;
  const messages = failure.message ? [failure.message] : [...new Set(Object.values(failure.fields))];
  return (
    <Alert variant="danger">
      {messages.length === 1 ? messages[0] : (
        <ul className="list-disc pl-5">
          {messages.map((m) => (
            <li key={m}>{m}</li>
          ))}
        </ul>
      )}
    </Alert>
  );
}



/* ------------------------------------- copy ------------------------------------- */

/** Clipboard API where available (secure contexts), else a selected textarea + execCommand. */
async function copyText(text: string): Promise<boolean> {
  try {
    if (window.isSecureContext && navigator.clipboard) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  let copied: boolean;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  }
  area.remove();
  return copied;
}

export function CopyButton({ text, label, children = "Copy" }: { text: string; label: string; children?: ReactNode }) {
  const copy = useFormRequest();
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button
        type="button"
        size="sm"
        variant="outline"
        aria-label={label}
        disabled={copy.busy}
        onClick={async () => {
          copy.begin();
          if (await copyText(text)) copy.succeed();
          else copy.fail("Could not copy: select the text and copy it yourself.");
        }}
      >
        {children}
      </Button>
      <span role="status" className="text-xs text-muted-foreground">
        {copy.state.status === "saved" ? "Copied." : copy.error}
      </span>
    </div>
  );
}

/* ------------------------------------- secret ------------------------------------- */

/** The token, shown once. The parent drops it from state on "Done". */
function SecretOnce({ token, name, onDone }: { token: string; name: string; onDone: () => void }) {
  return (
    <section className="flex flex-col gap-3 rounded-md border border-danger p-3" aria-label="New token">
      <h3 className="font-medium">Token for {name}</h3>
      <Alert variant="warning">
        <p className="font-medium">Copy it now: it is shown only this once.</p>
        <p className="mt-1">
          Slipcase keeps only a hash, so it cannot show it again. Put it in the agent&apos;s env file as <code>SLIPCASE_TOKEN</code> (mode 0600), never in a
          repository, a chat or a URL. If it is lost, rotate the token.
        </p>
      </Alert>
      <Input readOnly value={token} aria-label="Token (shown once)" className="font-mono text-sm break-all" onFocus={(e) => e.currentTarget.select()} />
      <div className="flex flex-wrap items-center gap-2">
        <CopyButton text={token} label="Copy token">
          Copy token
        </CopyButton>
        <Button type="button" size="sm" onClick={onDone}>
          Done, I have stored it
        </Button>
      </div>
    </section>
  );
}

/* ------------------------------------- snippets ------------------------------------- */

export function SnippetsPanel({ id }: { id: string }) {
  const q = useQuery({ queryKey: queryKeys.token.snippets(id), queryFn: () => agentsApi.snippets(id), retry: false });
  const [kind, setKind] = useState<string>("hermes_http");
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading connection settings…</p>;
  if (q.isError) return <Alert variant="danger">Could not load the connection settings.</Alert>;
  const s = q.data;
  const shown = s.snippets.find((x) => x.kind === kind) ?? s.snippets[0];
  return (
    <div className="flex min-w-0 flex-col gap-3" aria-label="Connection snippets" role="region">
      <p className="max-w-prose text-sm" data-testid="one-step-hint">
        On the server, <code className="break-all">./slipcase agent add &lt;name&gt; --user &lt;account&gt;</code> does all of this in one step (for this agent:{" "}
        <code className="break-all">./slipcase agent rotate {s.name} --user &lt;account&gt;</code>).
      </p>
      <p className="max-w-prose text-sm text-muted-foreground">
        Each snippet reads the token from the <code>{s.token_env_var}</code> environment variable, so paste it as is and put the token only in the env file.
      </p>
      {(!s.base_url_configured || !s.mcp_enabled) && (
        <Alert variant="warning">
          {!s.base_url_configured && (
            <p>
              No base URL is configured, so these use <code className="break-all">{s.base_url}</code>, the address of this page. Set the base URL in Settings if
              agents reach the server another way.
            </p>
          )}
          {!s.mcp_enabled && <p>MCP is off. Turn on “Let agents connect over MCP” in Settings before using an MCP snippet.</p>}
          <Link className={`${tapLink} mt-1 inline-block`} to="/settings?tab=people">
            Open Settings
          </Link>
        </Alert>
      )}
      <div className="flex flex-wrap gap-2" role="group" aria-label="Snippet format">
        {s.snippets.map((x) => (
          <Button key={x.kind} type="button" size="sm" variant={x.kind === shown?.kind ? "default" : "outline"} aria-pressed={x.kind === shown?.kind} onClick={() => setKind(x.kind)}>
            {x.title}
          </Button>
        ))}
      </div>
      {shown && (
        <div className="flex min-w-0 flex-col gap-2">
          <p className="text-sm">
            Goes in <code className="break-all">{shown.target}</code>
          </p>
          <pre data-testid="snippet-text" role="region" tabIndex={0} aria-label="Configuration snippet" className="max-w-full overflow-x-auto rounded-md border bg-muted p-3 font-mono text-xs">
            {shown.text}
          </pre>
          <CopyButton text={shown.text} label={`Copy ${shown.title}`} />
        </div>
      )}
      <p className="text-sm text-muted-foreground">
        The stdio snippets launch <code>slipcasectl mcp</code>: install the CLI on the agent&apos;s host and replace <code>/path/to/slipcasectl</code> with its
        path. Give the agent the agent guide and the skill in <code className="break-all">clients/agent-skill/slipcase/</code>.
      </p>
      <a className={`${tapLink} self-start text-sm`} href="/api/v1/agent-guide" target="_blank" rel="noreferrer">
        Open the agent guide
      </a>
    </div>
  );
}

/* ------------------------------------- pickers ------------------------------------- */

function ScopePicker({ value, onChange, caps, sponsorName }: { value: string[]; onChange: (next: string[]) => void; caps: Set<Scope>; sponsorName: string }) {
  const toggle = (s: Scope, on: boolean) => {
    const next = new Set(value);
    if (on) next.add(s);
    else next.delete(s);
    onChange(SCOPE_ORDER.filter((x) => next.has(x)));
  };
  return (
    <div className="flex flex-col gap-4">
      {(["read", "write"] as const).map((kind) => (
        <fieldset key={kind} className="flex flex-col gap-1">
          <legend className="mb-1 text-sm font-medium">{kind === "read" ? "Read only" : "Write: changes the catalog or history"}</legend>
          {SCOPES.filter((s) => s.kind === kind).map((s) => {
            const checked = value.includes(s.scope);
            const lacking = !caps.has(s.scope);
            return (
              <label key={s.scope} className="flex min-h-11 items-start gap-3 py-1 text-sm">
                <input type="checkbox" className="mt-0.5 size-5 shrink-0" checked={checked} disabled={lacking && !checked} onChange={(e) => toggle(s.scope, e.target.checked)} />
                <span>
                  {s.label} <code className="text-xs text-muted-foreground">{s.scope}</code>
                  <span className="block text-xs text-muted-foreground">{lacking ? `${sponsorName} does not have this, so the agent cannot either.` : s.hint}</span>
                </span>
              </label>
            );
          })}
        </fieldset>
      ))}
      <p className="text-xs text-muted-foreground">Agents can never administer Slipcase or approve changes.</p>
    </div>
  );
}

function GrantPicker({ people, grants, onChange, limit }: { people: PersonView[]; grants: Record<string, Choice>; onChange: (next: Record<string, Choice>) => void; limit: Record<string, Choice> }) {
  if (people.length === 0) return <p className="text-sm text-muted-foreground">No people yet.</p>;
  return (
    <ul className="flex flex-col gap-2">
      {people.map((p) => (
        <li key={p.id} className="grid grid-cols-[1fr_auto] items-center gap-2 rounded-md border bg-card p-2">
          <span className="min-w-0 text-sm break-words">
            {p.display_name}
            {limit[p.id] === "none" && <span className="block text-xs text-muted-foreground">The sponsor cannot see this person</span>}
          </span>
          <Select aria-label={`Agent access to ${p.display_name}`} className="w-auto" value={grants[p.id] ?? "none"} onChange={(e) => onChange({ ...grants, [p.id]: e.target.value as Choice })}>
            <option value="none">No access</option>
            <option value="view" disabled={!allows(limit[p.id], "view")}>
              View
            </option>
            <option value="edit" disabled={!allows(limit[p.id], "edit")}>
              View and log
            </option>
          </Select>
        </li>
      ))}
    </ul>
  );
}

function DefaultPersonSelect({ people, grants, value, onChange, error }: { people: PersonView[]; grants: Record<string, Choice>; value: string; onChange: (v: string) => void; error?: string | undefined }) {
  const granted = people.filter((p) => (grants[p.id] ?? "none") !== "none");
  return (
    <Field label="Default person (optional)" error={error} hint="Whose activity the agent logs when it does not name a person.">
      {(f) => (
        <Select {...f} value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">None</option>
          {granted.map((p) => (
            <option key={p.id} value={p.id}>
              {p.display_name}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}

function grantList(grants: Record<string, Choice>) {
  return Object.entries(grants)
    .filter(([, v]) => v !== "none")
    .map(([person_id, permission]) => ({ person_id, permission: permission as Permission }))
    .sort((a, b) => a.person_id.localeCompare(b.person_id));
}

/** Drop grants above the sponsor's access, and a default person who is no longer granted. */
function clampGrants(grants: Record<string, Choice>, limit: Record<string, Choice>): Record<string, Choice> {
  const out: Record<string, Choice> = {};
  for (const [id, v] of Object.entries(grants)) {
    const held = limit[id] ?? "none";
    out[id] = allows(held, v) ? v : held === "view" && v === "edit" ? "view" : "none";
  }
  return out;
}

/* ------------------------------------- issue wizard ------------------------------------- */

const EXPIRY = [
  { value: "365", label: "In one year (suggested)" },
  { value: "90", label: "In 90 days" },
  { value: "never", label: "Never" },
] as const;
type Expiry = (typeof EXPIRY)[number]["value"];

function expiresAt(choice: Expiry): string | null {
  if (choice === "never") return null;
  return new Date(Date.now() + Number(choice) * 86_400_000).toISOString();
}

type Wizard = { step: "step1" | "step2" | "submitting" | "issued" } | { step: "step3"; failure?: Failure };
function advanceWizard(state: Wizard, next: Wizard): Wizard {
  switch (state.step) {
    case "step1": return next.step === "step2" ? next : state;
    case "step2": return next.step === "step1" || next.step === "step3" ? next : state;
    case "step3": return next.step === "step2" || next.step === "submitting" ? next : state;
    case "submitting": return next.step === "step3" || next.step === "issued" ? next : state;
    case "issued": return state;
  }
}

function IssueWizard({ users, people, onIssued, onCancel }: { users: UserView[]; people: PersonView[]; onIssued: (token: string, view: AgentToken) => void; onCancel: () => void }) {
  const sponsors = users.filter((u) => u.is_active);
  const [wizard, dispatch] = useReducer(advanceWizard, { step: "step1" });
  const step = wizard.step === "step1" ? 1 : wizard.step === "step2" ? 2 : 3;
  const failure = wizard.step === "step3" ? wizard.failure ?? null : null;
  const busy = wizard.step === "submitting" || wizard.step === "issued";
  const [f, setF] = useState({ name: "", description: "", sponsor: "", expiry: "365" as Expiry, scopes: ["catalog:read"] as string[], grants: {} as Record<string, Choice>, defaultPerson: "" });
  const sponsor = sponsors.find((u) => u.id === f.sponsor);
  const caps = sponsorCaps(sponsor?.role);
  const limit = sponsorAccess(sponsor, people);
  const sponsorName = sponsor ? `${sponsor.display_name} (${sponsor.role})` : "The sponsor";
  const err = failure?.fields ?? {};

  function chooseSponsor(id: string) {
    const next = sponsors.find((u) => u.id === id);
    const nextCaps = sponsorCaps(next?.role);
    const grants = clampGrants(f.grants, sponsorAccess(next, people));
    setF({ ...f, sponsor: id, scopes: f.scopes.filter((x) => nextCaps.has(x as Scope)), grants, defaultPerson: grants[f.defaultPerson] && grants[f.defaultPerson] !== "none" ? f.defaultPerson : "" });
  }
  function setGrants(grants: Record<string, Choice>) {
    setF({ ...f, grants, defaultPerson: (grants[f.defaultPerson] ?? "none") === "none" ? "" : f.defaultPerson });
  }

  async function issue(e: FormEvent) {
    e.preventDefault();
    if (wizard.step === "step1") {
      if (f.name.trim() && f.sponsor) dispatch({ step: "step2" });
      return;
    }
    if (wizard.step === "step2") {
      if (f.scopes.length) dispatch({ step: "step3" });
      return;
    }
    if (wizard.step !== "step3") return;
    dispatch({ step: "submitting" });
    const body: AgentTokenCreate = {
      name: f.name.trim(),
      description: f.description.trim() || null,
      sponsor_user_id: f.sponsor,
      scopes: f.scopes,
      person_grants: grantList(f.grants),
      default_person_id: f.defaultPerson || null,
      expires_at: expiresAt(f.expiry),
    };
    try {
      const res = await agentsApi.create(body);
      if (!res.token) return dispatch({ step: "step3", failure: { message: "The server did not return the token secret. Check the agent list before issuing another token.", fields: {} } });
      dispatch({ step: "issued" });
      onIssued(res.token, res.agent_token);
    } catch (e) {
      dispatch({ step: "step3", failure: toFailure(e) });
    }
  }

  const steps = ["Name and sponsor", "What it may do", "Whose activity"];
  return (
    <form onSubmit={(e) => void issue(e)} className="flex max-w-xl flex-col gap-4 rounded-md border p-3" noValidate aria-label="Issue a token">
      <div>
        <h3 className="font-medium">Issue a token</h3>
        <p className="text-sm text-muted-foreground">
          Step {step} of 3: {steps[step - 1]}
        </p>
      </div>
      <FailureAlert failure={failure} />
      {step === 1 && (
        <>
          <Field label="Agent name" error={err["name"]} hint="Lowercase letters, digits, - or _ (up to 40). Shown in the audit log as agent:name.">
            {(p) => <Input {...p} autoComplete="off" autoCapitalize="none" spellCheck={false} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} maxLength={40} />}
          </Field>
          <Field label="Description (optional)" error={err["description"]}>
            {(p) => <Textarea {...p} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} maxLength={500} />}
          </Field>
          <Field label="Sponsor" error={err["sponsor_user_id"]} hint="The person answerable for this agent. It never gets more than they have, and stops when their account is disabled.">
            {(p) => (
              <Select {...p} value={f.sponsor} onChange={(e) => chooseSponsor(e.target.value)}>
                <option value="">Choose an account</option>
                {sponsors.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.display_name} ({u.username}, {u.role})
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Expires" error={err["expires_at"]}>
            {(p) => (
              <Select {...p} value={f.expiry} onChange={(e) => setF({ ...f, expiry: e.target.value as Expiry })}>
                {EXPIRY.map((x) => (
                  <option key={x.value} value={x.value}>
                    {x.label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </>
      )}
      {step === 2 && <ScopePicker value={f.scopes} onChange={(scopes) => setF({ ...f, scopes })} caps={caps} sponsorName={sponsorName} />}
      {step === 3 && (
        <>
          <p className="text-sm text-muted-foreground">Whose reading and viewing history the agent may see, or see and log. Without a person here it handles nobody&apos;s history.</p>
          <GrantPicker people={people.filter((p) => p.is_active)} grants={f.grants} onChange={setGrants} limit={limit} />
          <DefaultPersonSelect people={people} grants={f.grants} value={f.defaultPerson} onChange={(v) => setF({ ...f, defaultPerson: v })} error={err["default_person_id"]} />
          <div className="rounded-md bg-muted p-3 text-sm">
            <p>
              <span className="font-medium">{f.name.trim() || "(no name)"}</span>, sponsored by {sponsorName}
            </p>
            <p className="mt-1">May: {f.scopes.map(scopeLabel).join(", ") || "nothing"}</p>
            {f.scopes.some(isWrite) ? <p className="mt-1">This agent can change data.</p> : <p className="mt-1">Read only: it cannot change anything.</p>}
          </div>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        {step > 1 && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => dispatch({ step: step === 3 ? "step2" : "step1" })}>
            Back
          </Button>
        )}
        {step < 3 && (
          <Button type="submit" disabled={step === 1 ? !f.name.trim() || !f.sponsor : f.scopes.length === 0}>
            Next
          </Button>
        )}
        {step === 3 && (
          <Button type="submit" disabled={busy}>
            {busy ? "Issuing…" : "Issue token"}
          </Button>
        )}
        <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/* ------------------------------------- list page ------------------------------------- */

function TokenCard({ t }: { t: AgentToken }) {
  const def = t.person_grants.find((g) => g.person_id === t.default_person_id);
  return (
    <li className="flex flex-col gap-1 rounded-md border bg-card p-3 text-sm">
      <p className="flex flex-wrap items-center gap-2">
        <Link className={`${tapLink} font-medium`} to={`/settings/agents/${t.id}`} aria-label={`Manage ${t.name}`}>
          {t.name}
        </Link>
        <StatusBadge status={t.status} />
      </p>
      <p className="text-muted-foreground">
        Sponsor: {t.sponsor.username} · {t.scopes.some(isWrite) ? "Can change data" : "Read only"}: {t.scopes.map(scopeLabel).join(", ")}
      </p>
      <p className="text-muted-foreground">
        People: {t.person_grants.length ? t.person_grants.map((g) => `${g.display_name} (${g.permission === "edit" ? "view and log" : "view"})`).join(", ") : "none"}
        {def ? ` · Default: ${def.display_name}` : ""}
      </p>
      <p className="text-muted-foreground">Last used: {when(t.last_used_at)}</p>
    </li>
  );
}

/** Admin: list, issue and open agent tokens (contract 8.10). */
export function AgentsAdminPage() {
  const tokens = useQuery({ queryKey: TOKENS_KEY, queryFn: () => agentsApi.list(), retry: false });
  const users = useQuery({ queryKey: USERS_KEY, queryFn: () => activityApi.listUsers(), retry: false });
  const people = useQuery({ queryKey: PEOPLE_KEY, queryFn: () => activityApi.listPeople(true), retry: false });
  const qc = useQueryClient();
  type Issuance = { phase: "closed" | "wizard" } | { phase: "issued"; token: string; view: AgentToken };
  const [issuance, setIssuance] = useReducer((_: Issuance, next: Issuance) => next, { phase: "closed" });
  const issued = issuance.phase === "issued" ? issuance : null;
  const [showRevoked, setShowRevoked] = useState(false);
  const revokedId = useId();

  const items = tokens.data?.items ?? [];
  const visible = showRevoked ? items : items.filter((t) => t.status !== "REVOKED");
  return (
    <div className="flex flex-col gap-8">
      <Link to="/settings?tab=people" className="inline-flex min-h-11 items-center self-start text-sm text-muted-foreground underline">
        Settings
      </Link>
      <h1 className="font-serif text-2xl">Agents</h1>
      <p className="max-w-prose text-sm text-muted-foreground">
        An agent connects with its own token, sponsored by an account. It never gets more than its sponsor, every action is recorded as the agent, and revoking
        the token stops it on its next request. Start read only and widen it once it behaves.
      </p>
      {issued && (
        <section className="flex flex-col gap-4" aria-label="Agent issued">
          <h2 className="text-lg font-medium">{issued.view.name} is ready</h2>
          <SecretOnce token={issued.token} name={issued.view.name} onDone={() => setIssuance({ phase: "closed" })} />
          <h3 className="font-medium">Connect it</h3>
          <SnippetsPanel id={issued.view.id} />
          <Link className={`${tapLink} self-start text-sm`} to={`/settings/agents/${issued.view.id}`}>
            Open {issued.view.name}
          </Link>
        </section>
      )}
      <section className="flex flex-col gap-3" aria-label="Tokens">
        <h2 className="text-lg font-medium">Tokens</h2>
        {tokens.isError && <Alert variant="danger">Could not load agent tokens.</Alert>}
        {tokens.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
        {tokens.data && visible.length === 0 && <p className="text-sm text-muted-foreground">No agents yet.</p>}
        {visible.length > 0 && (
          <ul className="flex flex-col gap-2">
            {visible.map((t) => (
              <TokenCard key={t.id} t={t} />
            ))}
          </ul>
        )}
        {items.some((t) => t.status === "REVOKED") && (
          <label htmlFor={revokedId} className="flex min-h-11 items-center gap-3 self-start text-sm">
            <input id={revokedId} type="checkbox" className="size-5" checked={showRevoked} onChange={(e) => setShowRevoked(e.target.checked)} />
            Show revoked tokens
          </label>
        )}
        {issuance.phase === "wizard" ? (
          users.data && people.data ? (
            <IssueWizard
              users={users.data.items}
              people={people.data.items}
              onCancel={() => setIssuance({ phase: "closed" })}
              onIssued={(token, view) => {
                setIssuance({ phase: "issued", token, view });
                void refreshTokens(qc);
              }}
            />
          ) : users.isError || people.isError ? (
            <Alert variant="danger">Could not load accounts and people.</Alert>
          ) : (
            <p className="text-sm text-muted-foreground">Loading…</p>
          )
        ) : (
          <Button
            className="self-start"
            onClick={() => setIssuance({ phase: "wizard" })}
          >
            Issue a token
          </Button>
        )}
      </section>
    </div>
  );
}

/* ------------------------------------- one token ------------------------------------- */

function TokenEditForm({ token, sponsor, people }: { token: AgentToken; sponsor: UserView | undefined; people: PersonView[] }) {
  const qc = useQueryClient();
  const initialGrants: Record<string, Choice> = {};
  for (const g of token.person_grants) initialGrants[g.person_id] = g.permission;
  const initial = { name: token.name, description: token.description ?? "", scopes: SCOPE_ORDER.filter((s) => token.scopes.includes(s)) as string[], grants: initialGrants, defaultPerson: token.default_person_id ?? "" };
  const [f, setF] = useState(initial);
  const s = useIdempotentMutation(toFailure);
  const limit = sponsorAccess(sponsor, people);
  // Grants the token already holds stay selectable even if the sponsor has since lost them.
  const shown = people.filter((p) => p.is_active || initialGrants[p.id]);
  const err = s.failure?.fields ?? {};

  async function submit(e: FormEvent) {
    e.preventDefault();
    s.clear();
    const body: AgentTokenPatch = {};
    if (f.name.trim() !== initial.name) body.name = f.name.trim();
    if ((f.description.trim() || null) !== token.description) body.description = f.description.trim() || null;
    if (JSON.stringify(f.scopes) !== JSON.stringify(initial.scopes)) body.scopes = f.scopes;
    const grants = grantList(f.grants);
    if (JSON.stringify(grants) !== JSON.stringify(grantList(initial.grants))) body.person_grants = grants;
    if (f.defaultPerson !== initial.defaultPerson) body.default_person_id = f.defaultPerson || null;
    if (Object.keys(body).length === 0) return;
    const res = await s.save({ id: token.id, body }, (headers) => agentsApi.patch(token.id, body, headers));
    if (res) {
      await refreshTokens(qc, token.id);
    }
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="flex max-w-xl flex-col gap-4" noValidate aria-label="Edit agent">
      <FailureAlert failure={s.failure} />
      {s.status === "success" && <Alert>Saved. The agent gets the new permissions on its next request.</Alert>}
      <Field label="Agent name" error={err["name"]}>
        {(p) => <Input {...p} autoComplete="off" autoCapitalize="none" spellCheck={false} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} maxLength={40} />}
      </Field>
      <Field label="Description" error={err["description"]}>
        {(p) => <Textarea {...p} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} maxLength={500} />}
      </Field>
      <ScopePicker value={f.scopes} onChange={(scopes) => setF({ ...f, scopes })} caps={sponsorCaps(sponsor?.role)} sponsorName={sponsor ? `${sponsor.display_name} (${sponsor.role})` : "The sponsor"} />
      <div className="flex flex-col gap-2">
        <h3 className="text-sm font-medium">People</h3>
        <GrantPicker
          people={shown}
          grants={f.grants}
          limit={limit}
          onChange={(grants) => setF({ ...f, grants, defaultPerson: (grants[f.defaultPerson] ?? "none") === "none" ? "" : f.defaultPerson })}
        />
      </div>
      <DefaultPersonSelect people={people} grants={f.grants} value={f.defaultPerson} onChange={(v) => setF({ ...f, defaultPerson: v })} error={err["default_person_id"]} />
      <Button type="submit" disabled={s.busy} className="self-start">
        {s.busy ? "Saving…" : "Save changes"}
      </Button>
    </form>
  );
}

function AuditList({ id }: { id: string }) {
  const LIMIT = 20;
  const [offset, setOffset] = useState(0);
  const q = useQuery({ queryKey: queryKeys.token.audit(id, offset), queryFn: () => agentsApi.audit(id, LIMIT, offset), retry: false });
  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (q.isError) return <Alert variant="danger">Could not load the activity log.</Alert>;
  const page = q.data;
  return (
    <div className="flex flex-col gap-2">
      {page.items.length === 0 && <p className="text-sm text-muted-foreground">Nothing recorded yet. Reads are not logged; changes are.</p>}
      <ul className="flex flex-col gap-2" aria-label="Agent activity log">
        {page.items.map((e) => (
          <li key={e.id} className="rounded-md border bg-card p-2 text-sm">
            <p className="break-words">{e.summary}</p>
            <p className="text-xs text-muted-foreground">
              {when(e.occurred_at)} · {e.relation === "by_token" ? "by the agent" : `by ${e.actor.label}`} · <code>{e.action}</code>
            </p>
          </li>
        ))}
      </ul>
      {page.total > LIMIT && (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>
            Newer
          </Button>
          <Button type="button" size="sm" variant="outline" disabled={offset + LIMIT >= page.total} onClick={() => setOffset(offset + LIMIT)}>
            Older
          </Button>
          <span className="text-xs text-muted-foreground">
            {offset + 1}–{Math.min(offset + LIMIT, page.total)} of {page.total}
          </span>
        </div>
      )}
    </div>
  );
}

function RotateRevoke({ token, onRotated }: { token: AgentToken; onRotated: (secret: string) => void }) {
  const qc = useQueryClient();
  const { state: modal, dispatch } = useDecisionDialog<"rotate" | "revoke", Failure>();
  const keys = useRef(new SubmissionKey());
  const busy = modal.kind !== "closed" && modal.request.status === "submitting";
  const failure = modal.kind !== "closed" && modal.request.status === "error" ? modal.request.failure : null;

  async function confirm() {
    if (modal.kind === "closed" || busy) return;
    dispatch({ type: "submit" });
    try {
      if (modal.kind === "rotate") {
        const res = await agentsApi.rotate(token.id);
        if (!res.token) return dispatch({ type: "error", failure: { message: "The server did not return the new token secret.", fields: {} } });
        onRotated(res.token);
      } else {
        const reason = modal.reason.trim() || null;
        await agentsApi.revoke(token.id, reason, keys.current.for({ id: token.id, reason }));
        keys.current.reset();
      }
      dispatch({ type: "success" });
      await refreshTokens(qc, token.id);
    } catch (e) {
      dispatch({ type: "error", failure: toFailure(e) });
    }
  }
  return (
    <div className="flex flex-col gap-2">
      <p className="max-w-prose text-sm text-muted-foreground">Rotating issues a new secret and stops the current one at once. Revoking stops the agent for good.</p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={() => dispatch({ type: "open", kind: "rotate" })}>
          Rotate token
        </Button>
        <Button type="button" variant="danger" onClick={() => dispatch({ type: "open", kind: "revoke" })}>
          Revoke
        </Button>
      </div>
      <Dialog open={modal.kind === "rotate"} onClose={() => dispatch({ type: "close" })} title={`Rotate ${token.name}'s token?`}>
        <p className="text-sm">The current token stops working on its next request. The agent fails until you paste the new token into its env file.</p>
        <FailureAlert failure={failure} />
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="danger" disabled={busy} onClick={() => void confirm()}>
            Rotate now
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => dispatch({ type: "close" })}>
            Cancel
          </Button>
        </div>
      </Dialog>
      <Dialog open={modal.kind === "revoke"} onClose={() => dispatch({ type: "close" })} title={`Revoke ${token.name}?`}>
        <p className="text-sm">The agent is refused from its next request, on REST, the CLI and MCP. This cannot be undone; issue a new token to reconnect it.</p>
        <FailureAlert failure={failure} />
        <Field label="Reason (optional, kept in the audit log)">
          {(p) => <Input {...p} value={modal.kind === "revoke" ? modal.reason : ""} disabled={busy} onChange={(e) => dispatch({ type: "edit", reason: e.target.value })} maxLength={200} />}
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="danger" disabled={busy} onClick={() => void confirm()}>
            Revoke token
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => dispatch({ type: "close" })}>
            Cancel
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

export function AgentAdminPage() {
  const { id = "" } = useParams();
  const token = useQuery({ queryKey: queryKeys.token.detail(id), queryFn: () => agentsApi.get(id), retry: false });
  const users = useQuery({ queryKey: USERS_KEY, queryFn: () => activityApi.listUsers(), retry: false });
  const people = useQuery({ queryKey: PEOPLE_KEY, queryFn: () => activityApi.listPeople(true), retry: false });
  const [secret, setSecret] = useState<string | null>(null);

  const back = (
    <Link to="/settings/agents" className="inline-flex min-h-11 items-center self-start text-sm text-muted-foreground underline">
      Agents
    </Link>
  );
  if (token.isPending || people.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (token.isError || people.isError) {
    const missing = token.error instanceof ApiError && token.error.status === 404;
    return (
      <div className="flex flex-col gap-4">
        {back}
        <Alert variant="danger">{missing ? "That agent token does not exist." : "Could not load this agent."}</Alert>
      </div>
    );
  }
  const t = token.data;
  const sponsor = users.data?.items.find((u) => u.id === t.sponsor.id);
  const def = t.person_grants.find((g) => g.person_id === t.default_person_id);
  const revoked = t.status === "REVOKED";
  return (
    <div className="flex flex-col gap-8">
      {back}
      <h1 className="flex flex-wrap items-center gap-3 font-serif text-2xl">
        {t.name} <StatusBadge status={t.status} />
      </h1>
      {t.status === "NEEDS_ROTATION" && <Alert variant="warning">Rotate this token and give the new secret to the agent to restore its access.</Alert>}
      {secret && <SecretOnce token={secret} name={t.name} onDone={() => setSecret(null)} />}
      <section className="flex flex-col gap-2" aria-label="Summary">
        <dl className="grid max-w-xl grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-muted-foreground">Sponsor</dt>
          <dd className="break-words">
            {t.sponsor.username}
            {!t.sponsor.is_active && " (disabled)"}
          </dd>
          <dt className="text-muted-foreground">May</dt>
          <dd className="break-words">{t.scopes.map(scopeLabel).join(", ")}</dd>
          <dt className="text-muted-foreground">In effect now</dt>
          <dd className="break-words">{t.effective_scopes.length ? t.effective_scopes.map(scopeLabel).join(", ") : "Nothing"}</dd>
          <dt className="text-muted-foreground">People</dt>
          <dd className="break-words">{t.person_grants.length ? t.person_grants.map((g) => `${g.display_name} (${g.permission === "edit" ? "view and log" : "view"})`).join(", ") : "None"}</dd>
          <dt className="text-muted-foreground">Default person</dt>
          <dd>{def?.display_name ?? "None"}</dd>
          <dt className="text-muted-foreground">Last used</dt>
          <dd>{when(t.last_used_at)}</dd>
          <dt className="text-muted-foreground">Expires</dt>
          <dd>{when(t.expires_at)}</dd>
          <dt className="text-muted-foreground">Issued</dt>
          <dd className="break-words">
            {when(t.created_at)} by {t.created_by}
          </dd>
          {t.revoked_at && (
            <>
              <dt className="text-muted-foreground">Revoked</dt>
              <dd>{when(t.revoked_at)}</dd>
            </>
          )}
        </dl>
        {t.description && <p className="max-w-prose text-sm text-muted-foreground">{t.description}</p>}
      </section>
      {!revoked && (
        <section className="flex flex-col gap-3">
          <h2 className="text-lg font-medium">Connect an agent</h2>
          <SnippetsPanel id={t.id} />
        </section>
      )}
      {!revoked && (
        <section className="flex flex-col gap-3">
          <h2 className="text-lg font-medium">Permissions</h2>
          {users.isError && <Alert variant="danger">Could not load the sponsor&apos;s account, so limits are not shown.</Alert>}
          <TokenEditForm key={JSON.stringify([t, sponsor?.role, sponsor?.person_access])} token={t} sponsor={sponsor} people={people.data.items} />
        </section>
      )}
      {!revoked && (
        <section className="flex flex-col gap-3">
          <h2 className="text-lg font-medium">Rotate or revoke</h2>
          <RotateRevoke token={t} onRotated={setSecret} />
        </section>
      )}
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Activity log</h2>
        <AuditList id={t.id} />
      </section>
    </div>
  );
}
