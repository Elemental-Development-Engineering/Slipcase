import { useFormRequest } from "@/lib/form-request";
import { queryKeys } from "@/lib/api/query-keys";
import { safeHttpUrl } from "@/lib/safe-http-url";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, ok, type Schemas } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";

type Provider = Schemas["ProviderSetting"];
type SettingsUpdate = Schemas["SettingsUpdateResponse"];

const MEDIA_LABEL: Record<string, string> = {
  BOOK: "Books",
  FILM: "Films",
  TV_SERIES: "TV series",
};

/** Where to get a free key, per provider that needs one. */
const KEY_SIGNUP: Record<string, string> = {
  tmdb: "https://www.themoviedb.org/settings/api",
};

/** Short name used in the key field's label ("TMDB API key"). */
const KEY_LABEL: Record<string, string> = {
  tmdb: "TMDB",
};

function mediaTypes(types: string[]): string {
  return types.map((t) => MEDIA_LABEL[t] ?? t.toLowerCase().replace(/_/g, " ")).join(", ");
}

/** One plain-language status line. Never shows a key; only says whether one is set and where. */
export function providerStatus(p: Provider): string {
  if (p.usable) return "Ready";
  if (p.reason === "missing_credentials" || (p.enabled && p.credentials_required && !p.credentials_configured)) {
    return p.credentials_env
      ? `Needs an API key. Paste one below, or set ${p.credentials_env} in the server's environment.`
      : "Needs an API key. Paste one below.";
  }
  return "Off";
}

/**
 * The provider's API key: write-only. The server never returns it, so the field always starts
 * empty; only whether a key is set, and where from, is shown.
 */
function ProviderKey({ provider }: { provider: Provider }) {
  const request = useFormRequest<string>();
  const { busy, error } = request;
  const fieldErr = request.fields.api_key;
  const done = request.state.status === "saved" ? request.state.result : null;
  const qc = useQueryClient();
  const [value, setValue] = useState("");
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (fieldErr) input.current?.focus();
  }, [fieldErr]);
  const short = KEY_LABEL[provider.name] ?? provider.display_name;
  const signup = safeHttpUrl(KEY_SIGNUP[provider.name]);
  const id = `provider-${provider.name}-key`;

  if (provider.credentials_source === "env") {
    return (
      <p className="text-sm text-muted-foreground">
        The key is set by {provider.credentials_env} in the server's environment, so it cannot be changed here.
      </p>
    );
  }

  const path = { params: { path: { name: provider.name } } };

  async function run(action: () => Promise<SettingsUpdate>, message: (after: Provider | undefined, res: SettingsUpdate) => string) {
    request.begin();
    try {
      const res = await action();
      setValue("");
      request.succeed(message(res.providers.find((p) => p.name === provider.name), res));
      await qc.invalidateQueries({ queryKey: queryKeys.settings });
    } catch (e) {
      if (!(e instanceof ApiError)) {
        request.fail(NETWORK_ERROR_MESSAGE);
        return;
      }
      const issue = e.fieldIssues.find((i) => i.field === "api_key");
      if (issue?.code === "setting_read_only") {
        request.fail(issue.message);
        await qc.invalidateQueries({ queryKey: queryKeys.settings });
      } else if (issue) {
        // A refused or malformed key: say why on the field and put the cursor back there.
        request.fail(null, { api_key: issue.message });
      } else {
        request.fail(e.message);
      }
    }
  }

  const save = (e: FormEvent) => {
    e.preventDefault();
    const key = value.trim();
    if (!key) {
      request.fail(null, { api_key: "Paste the key first." });
      return;
    }
    void run(
      () => ok(api.PUT("/api/v1/settings/providers/{name}/credential", { ...path, body: { api_key: key } })),
      (after, res) => {
        const on = after?.enabled ?? provider.enabled;
        const first = on && !provider.enabled ? `Key saved and ${short} switched on.` : on ? `Key saved. ${short} uses it from the next lookup.` : `Key saved. Switch ${short} on above to use it.`;
        const unchecked = (res.warnings ?? []).find((w) => w.code === "KEY_NOT_CHECKED");
        if (!unchecked) return first;
        return unchecked.details?.["reason"] === "offline"
          ? `${first} It could not be checked, because online lookups are paused (offline mode).`
          : `${first} It could not be checked, because ${short} did not answer. If lookups later say the key was refused, paste it again.`;
      },
    );
  };

  const remove = () =>
    void run(
      () => ok(api.DELETE("/api/v1/settings/providers/{name}/credential", path)),
      (after) => (provider.enabled && after && !after.enabled ? `Key removed and ${short} switched off.` : "Key removed."),
    );

  const saved = provider.credentials_source === "settings";
  return (
    <form onSubmit={save} className="flex flex-col gap-2 rounded-md border border-dashed p-3" noValidate data-testid={id}>
      {error && <Alert variant="danger">{error}</Alert>}
      {done && <Alert>{done}</Alert>}
      {saved && <p className="text-sm">A key is saved in Settings.</p>}
      <Field
        label={saved ? `Replace the ${short} API key` : `${short} API key`}
        error={fieldErr}
        hint={`The API key (v3) or API Read Access Token (v4) from your ${short} account. It is kept on the server and never shown again.`}
      >
        {(p) => (
          <Input
            {...p}
            ref={input}
            type="password"
            disabled={busy}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              request.reset();
            }}
            autoComplete="off"
            spellCheck={false}
          />
        )}
      </Field>
      {signup && (
        <a className="inline-flex min-h-11 items-center self-start text-sm underline" href={signup} target="_blank" rel="noopener noreferrer">
          Get a free key
        </a>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm" disabled={busy}>
          {busy ? "Saving…" : "Save key"}
        </Button>
        {saved && (
          <Button type="button" size="sm" variant="outline" disabled={busy} onClick={remove}>
            Remove key
          </Button>
        )}
      </div>
    </form>
  );
}

function ProviderRow({ provider }: { provider: Provider }) {
  const request = useFormRequest();
  const { busy, error } = request;
  const qc = useQueryClient();
  const keys = useRef(new SubmissionKey());
  const terms = safeHttpUrl(provider.terms_url);
  const id = `provider-${provider.name}`;

  async function change(next: boolean) {
    request.begin();
    const body = { providers: { [provider.name]: { enabled: next } }, confirm_origin_change: false };
    try {
      await ok(api.PATCH("/api/v1/settings", { headers: keys.current.for(body), body }));
      keys.current.reset();
      await qc.invalidateQueries({ queryKey: queryKeys.settings });
      request.succeed();
    } catch (e) {
      if (!(e instanceof ApiError)) {
        request.fail(NETWORK_ERROR_MESSAGE);
        return;
      }
      keys.current.reset();
      if (e.fieldIssues.some((i) => i.code === "setting_read_only")) {
        request.fail(`Set by the ${provider.env_var} environment variable, so it cannot be changed here.`);
      } else if (e.fieldIssues.some((i) => i.code === "unknown_provider")) {
        request.fail(`${provider.display_name} is not available on this server.`);
      } else {
        request.fail(e.message);
      }
      // The server's view may differ from ours (for example the environment changed).
      await qc.invalidateQueries({ queryKey: queryKeys.settings });
    }
  }

  return (
    <li className="flex flex-col gap-2 rounded-md border bg-card p-3" data-testid={id}>
      {error && <Alert variant="danger">{error}</Alert>}
      <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between sm:gap-3">
        <div>
          <h3 className="font-medium">{provider.display_name}</h3>
          <p className="text-xs text-muted-foreground">{mediaTypes(provider.media_types)}</p>
        </div>
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input
            type="checkbox"
            role="switch"
            className="size-5 shrink-0 max-sm:size-11"
            checked={provider.enabled}
            disabled={busy || provider.read_only}
            aria-describedby={provider.read_only ? `${id}-ro` : undefined}
            onChange={(e) => void change(e.target.checked)}
          />
          <span>Use {provider.display_name}</span>
        </label>
      </div>
      {provider.read_only && (
        <p id={`${id}-ro`} className="text-xs text-muted-foreground">
          Set by the {provider.env_var} environment variable
        </p>
      )}
      <p className="text-sm" data-testid={`${id}-status`}>
        {providerStatus(provider)}
      </p>
      {provider.credentials_required && <ProviderKey provider={provider} />}
      <p className="text-xs text-muted-foreground">{provider.attribution}</p>
      {terms ? <a className="inline-flex min-h-11 items-center self-start text-sm underline" href={terms} target="_blank" rel="noopener noreferrer">
        {provider.display_name} terms
      </a> : <span>{provider.display_name} terms</span>}
    </li>
  );
}

export function ProviderSources({ providers }: { providers: Provider[] }) {
  return (
    <div className="flex max-w-xl flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        Metadata lookups are optional. A source only suggests titles, details and artwork; nothing changes in your catalog until someone reviews and accepts it.
      </p>
      <ul className="flex flex-col gap-3">
        {providers.map((p) => (
          <ProviderRow key={p.name} provider={p} />
        ))}
      </ul>
    </div>
  );
}
