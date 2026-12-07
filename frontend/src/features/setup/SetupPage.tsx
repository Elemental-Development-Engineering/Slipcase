import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, NETWORK_ERROR_MESSAGE, ok, type Schemas } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { SecureAddressOffer, useSecureAddress } from "@/features/help/SecureAddress";
import { tapLink } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { useEstablishSession } from "@/features/auth/auth";

export const setupStatusKey = ["setup-status"] as const;

export function useSetupStatus() {
  return useQuery({
    queryKey: setupStatusKey,
    queryFn: () => ok(api.GET("/api/v1/setup")),
    staleTime: 30_000,
  });
}

const LOOPBACK = /^(localhost|.*\.localhost|127(\.\d+){3}|\[::1\]|0\.0\.0\.0)$/i;

/** Pre-fill with the current origin, except loopback (the server never pins localhost; ADR-0010). */
function defaultBaseUrl(): string {
  const { origin, hostname } = window.location;
  return LOOPBACK.test(hostname.replace(/\.$/, "")) ? "" : origin;
}

/** The browser's IANA time zone (Europe/Berlin), or "" when it cannot tell. */
function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? "";
  } catch {
    return "";
  }
}

function knownTimeZones(): string[] {
  const intl = Intl as { supportedValuesOf?: (key: string) => string[] };
  try {
    return intl.supportedValuesOf?.("timeZone") ?? [];
  } catch {
    return [];
  }
}

const CROCKFORD = /^[0-9A-HJKMNP-TV-Z]{12}$/;

/**
 * A setup code in its canonical XXXX-XXXX-XXXX form, normalised the way the server does
 * (case, spaces and hyphens ignored; O read as 0, I and L as 1), or null when it cannot be one.
 */
export function normalizeSetupCode(value: string): string | null {
  const raw = value.replace(/[\s-]/g, "").toUpperCase().replace(/O/g, "0").replace(/[IL]/g, "1");
  if (!CROCKFORD.test(raw)) return null;
  return `${raw.slice(0, 4)}-${raw.slice(4, 8)}-${raw.slice(8, 12)}`;
}

/** The `code` a setup link (`/setup#code=XXXX-XXXX-XXXX`) carries, as it came (trimmed), even if it is not a valid code. */
export function rawCodeFromHash(hash: string): string | null {
  if (!hash.startsWith("#")) return null;
  const value = new URLSearchParams(hash.slice(1)).get("code")?.trim();
  return value ? value.slice(0, 64) : null;
}

/** The code carried by a setup link, normalised, if the fragment holds a valid one. */
export function codeFromHash(hash: string): string | null {
  const raw = rawCodeFromHash(hash);
  return raw ? normalizeSetupCode(raw) : null;
}

/** The fragment to carry over to /setup: a setup link's `#code=…` (valid or not, so a damaged one can be fixed), else nothing. */
export function setupLinkHash(hash: string): string {
  return rawCodeFromHash(hash) !== null ? hash : "";
}

const CODE_HINT = (
  <>
    Your installer printed it. Or run <code>./accession setup-link</code> in the install folder, or look for SETUP CODE in the container
    log.
  </>
);

type Step = "form" | "confirm-origin" | "done";
type BookLookups = Schemas["SetupBookLookups"];

function LookupsOutcome({ lookups }: { lookups: BookLookups | undefined }) {
  if (!lookups) return null;
  if (lookups.enabled && lookups.offline) {
    return (
      <p className="mt-1">
        Open Library is switched on, but the server has PROVIDERS_OFFLINE set, so no lookups go out until it is removed.
      </p>
    );
  }
  if (lookups.enabled) {
    return <p className="mt-1">Book lookups are on: scanning a book's barcode looks it up on Open Library.</p>;
  }
  if (lookups.read_only) {
    return (
      <p className="mt-1">
        Book lookups are off. The server's PROVIDERS_ENABLED setting decides which lookups run, so the choice here was not used. To
        turn them on, add openlibrary to PROVIDERS_ENABLED.
      </p>
    );
  }
  return (
    <p className="mt-1">
      Book lookups are off. To turn them on, go to{" "}
      <Link className={tapLink} to="/settings">
        Settings, Metadata sources
      </Link>
      .
    </p>
  );
}

export function SetupPage() {
  const status = useSetupStatus();
  const establish = useEstablishSession();
  const navigate = useNavigate();
  const location = useLocation();
  const qc = useQueryClient();

  // A setup link (`/setup#code=…`) fills the code in. The fragment never reaches the server. A
  // truncated or garbled one is shown as it came, so the person can see it and fix it.
  const [rawLinkCode] = useState(() => rawCodeFromHash(location.hash));
  const linkCode = rawLinkCode !== null ? normalizeSetupCode(rawLinkCode) : null;
  const [initialBaseUrl] = useState(defaultBaseUrl);
  const [form, setForm] = useState({
    setup_code: linkCode ?? rawLinkCode ?? "",
    username: "",
    password: "",
    display_name: "",
    base_url: initialBaseUrl,
    timezone: browserTimeZone(),
  });
  const [lookups, setLookups] = useState(true);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [step, setStep] = useState<Step>("form");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [alreadyDone, setAlreadyDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [savedBaseUrl, setSavedBaseUrl] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<BookLookups | undefined>(undefined);
  const doneHeading = useRef<HTMLHeadingElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const formAlert = useRef<HTMLDivElement>(null);
  // Bumped after a failed submit: focus then goes to the first invalid field, else to the alert.
  const [failed, setFailed] = useState(0);
  const [zones] = useState(knownTimeZones);
  // Offered on the done screen when this page is plain HTTP and the server also answers securely.
  const secureScan = useSecureAddress("/scan");

  // Take the code out of the address bar so it is not left in history, bookmarks or screenshots.
  useEffect(() => {
    if (location.hash) {
      void navigate({ pathname: location.pathname, search: location.search }, { replace: true, state: location.state });
    }
  }, [location.hash, location.pathname, location.search, location.state, navigate]);

  useEffect(() => {
    if (step === "done") doneHeading.current?.focus();
  }, [step]);

  useEffect(() => {
    if (failed === 0 || step !== "form") return;
    const invalid = formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]');
    (invalid ?? formAlert.current)?.focus();
  }, [failed, step]);

  if (status.data && !status.data.setup_required && step !== "done" && !alreadyDone) {
    return <Navigate to="/login" replace />;
  }

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  async function submit(confirmOrigin: boolean) {
    setBusy(true);
    setErrors({});
    setFormError(null);
    try {
      const base = form.base_url.trim();
      const tz = form.timezone.trim();
      const res = await ok(
        api.POST("/api/v1/setup", {
          body: {
            setup_code: form.setup_code.trim(),
            username: form.username.trim(),
            password: form.password,
            display_name: form.display_name.trim(),
            base_url: base === "" ? null : base,
            confirm_origin_change: confirmOrigin,
            timezone: tz === "" ? null : tz,
            enable_book_lookups: lookups,
          },
        }),
      );
      await establish(res);
      setSavedBaseUrl(res.notice?.base_url ?? (base === "" ? null : base));
      setOutcome(res.book_lookups);
      setStep("done");
      qc.setQueryData(setupStatusKey, { setup_required: false });
    } catch (e) {
      if (!(e instanceof ApiError)) {
        setStep("form");
        setFormError(NETWORK_ERROR_MESSAGE);
        setFailed((n) => n + 1);
        return;
      }
      if (!(e.code === "VALIDATION_FAILED" && e.details["reason"] === "base_url_origin_mismatch")) setFailed((n) => n + 1);
      if (e.code === "VALIDATION_FAILED" && e.details["reason"] === "base_url_origin_mismatch") {
        setStep("confirm-origin");
      } else if (e.status === 401 && e.details["reason"] === "invalid_setup_code") {
        setStep("form");
        setErrors({
          setup_code:
            "That setup code is not right. A new code is made at every restart, so use the newest one from the installer, ./accession setup-link or the container log.",
        });
      } else if (e.code === "SETUP_ALREADY_COMPLETE") {
        setAlreadyDone(true);
        setStep("form");
        setFormError("Setup has already been completed.");
      } else if (e.code === "VALIDATION_FAILED") {
        setStep("form");
        const map = issuesToMap(e.fieldIssues);
        setErrors(map);
        if (map["base_url"] || map["timezone"]) setAdvancedOpen(true);
        setFormError(e.fieldIssues.length ? null : e.message);
      } else if (e.code === "RATE_LIMITED") {
        setStep("form");
        setFormError("Too many attempts. Wait a few minutes and try again.");
      } else {
        setStep("form");
        setFormError(e.message);
      }
    } finally {
      setBusy(false);
    }
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submit(false);
  };

  // From a link the code is already right: show it quietly at the end. Otherwise ask for it first.
  const quietCode = linkCode !== null && !errors["setup_code"];
  const brokenLink = rawLinkCode !== null && linkCode === null;
  const codeHint = quietCode ? (
    "Filled in from your setup link. Nothing to do here."
  ) : brokenLink ? (
    <>
      The code from your setup link looks incomplete. Check it against the code your installer printed (or run{" "}
      <code>./accession setup-link</code> in the install folder) and correct it here.
    </>
  ) : (
    CODE_HINT
  );
  const codeField = (
    <div className={quietCode ? "rounded-md border border-dashed p-3 text-muted-foreground" : undefined}>
      <Field label="Setup code" error={errors["setup_code"]} hint={codeHint}>
        {(p) => (
          <Input
            {...p}
            value={form.setup_code}
            onChange={set("setup_code")}
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            placeholder="XXXX-XXXX-XXXX"
            className={quietCode ? "font-mono text-muted-foreground" : "font-mono"}
            required
          />
        )}
      </Field>
    </div>
  );

  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col justify-center gap-6 px-4 py-8">
      {step !== "done" && (
        <header>
          <h1 className="font-serif text-3xl">Welcome to Accession</h1>
          <p className="mt-1 text-sm text-muted-foreground">Create the first account. It becomes the administrator.</p>
        </header>
      )}

      {step === "form" && (
        <form ref={formRef} onSubmit={onSubmit} className="flex flex-col gap-4" noValidate>
          {formError && (
            <Alert variant="danger" ref={formAlert} tabIndex={-1} className="outline-none">
              {formError}{" "}
              {alreadyDone && (
                <Link className={tapLink} to="/login">
                  Go to sign in
                </Link>
              )}
            </Alert>
          )}
          {!quietCode && codeField}
          <Field label="Display name" error={errors["display_name"]} hint="How your name is shown in the app.">
            {(p) => <Input {...p} value={form.display_name} onChange={set("display_name")} autoComplete="name" required />}
          </Field>
          <Field label="Username" error={errors["username"]} hint="Lowercase letters, digits, dot, dash or underscore; 3 to 32 characters.">
            {(p) => <Input {...p} value={form.username} onChange={set("username")} autoComplete="username" autoCapitalize="none" required />}
          </Field>
          <Field label="Password" error={errors["password"]} hint="At least 12 characters. A passphrase works well.">
            {(p) => <Input {...p} type="password" value={form.password} onChange={set("password")} autoComplete="new-password" required />}
          </Field>
          <div className="flex flex-col gap-1">
            <label className="flex min-h-11 items-center gap-2 text-sm font-medium">
              <input
                type="checkbox"
                className="size-5"
                checked={lookups}
                onChange={(e) => setLookups(e.target.checked)}
                aria-describedby="setup-lookups-hint"
              />
              <span>Look up book details online (Open Library)</span>
            </label>
            <p id="setup-lookups-hint" className="text-xs text-muted-foreground">
              When you scan or search for a book, the barcode or ISBN number and the search text go to openlibrary.org. Nothing about you
              or your library is sent. You can change this any time in Settings.
            </p>
          </div>
          {quietCode && codeField}
          <details
            className="rounded-md border p-3"
            open={advancedOpen}
            onToggle={(e) => setAdvancedOpen((e.currentTarget as HTMLDetailsElement).open)}
          >
            <summary className="flex min-h-11 cursor-pointer items-center text-sm font-medium">Advanced</summary>
            <div className="mt-2 flex flex-col gap-4">
              <Field
                label="Base URL (optional)"
                error={errors["base_url"]}
                hint={
                  initialBaseUrl !== "" && form.base_url === initialBaseUrl
                    ? "The address people use to reach this server, filled in from the address of this page. Clear it to set it later in Settings."
                    : "The address people use to reach this server. Leave empty to set it later in Settings."
                }
              >
                {(p) => <Input {...p} type="url" value={form.base_url} onChange={set("base_url")} placeholder="https://catalog.example.lan" />}
              </Field>
              <Field
                label="Time zone"
                error={errors["timezone"]}
                hint="Taken from this browser. Used for dates such as today's reading activity. You can change it later in Settings."
              >
                {(p) => (
                  <Input
                    {...p}
                    value={form.timezone}
                    onChange={set("timezone")}
                    list={zones.length ? "setup-timezones" : undefined}
                    autoComplete="off"
                    spellCheck={false}
                    placeholder="Europe/Berlin"
                  />
                )}
              </Field>
              {zones.length > 0 && (
                <datalist id="setup-timezones">
                  {zones.map((z) => (
                    <option key={z} value={z} />
                  ))}
                </datalist>
              )}
            </div>
          </details>
          <Button type="submit" disabled={busy}>
            {busy ? "Creating account…" : "Create account"}
          </Button>
        </form>
      )}

      {step === "confirm-origin" && (
        <div className="flex flex-col gap-4">
          <Alert variant="warning">
            <p className="font-medium">The base URL does not match this page.</p>
            <p className="mt-1">
              You entered <code>{form.base_url}</code>, but you are using <code>{window.location.origin}</code>. If the
              entered address is wrong, other devices may not reach the app until it is fixed.
            </p>
            <p className="mt-1">
              To fix it later, open Accession at this server&apos;s IP address (that always works) and change it in Settings → Address. Or,
              in the install folder, run <code className="break-all">docker compose exec accession accession-admin set-base-url</code>{" "}
              followed by the right address.
            </p>
          </Alert>
          <Button onClick={() => void submit(true)} disabled={busy}>
            {busy ? "Creating account…" : "Use it anyway"}
          </Button>
          <Button variant="outline" onClick={() => setStep("form")} disabled={busy}>
            Go back and edit
          </Button>
        </div>
      )}

      {step === "done" && (
        <div className="flex flex-col gap-4">
          <h2 ref={doneHeading} tabIndex={-1} className="font-serif text-2xl outline-none">
            You are set up
          </h2>
          <Alert>
            <p className="font-medium">You are signed in as the administrator.</p>
            <LookupsOutcome lookups={outcome} />
          </Alert>
          {secureScan && (
            <div className="flex flex-col gap-2 rounded-md border bg-muted p-3 text-sm">
              <p>To scan with your phone&apos;s camera, switch to the secure address.</p>
              <SecureAddressOffer url={secureScan} />
            </div>
          )}
          <Button asChild>
            <Link to="/scan" replace>
              Add your first item
            </Link>
          </Button>
          <Button asChild variant="outline">
            <Link to="/library" replace>
              Go to the library
            </Link>
          </Button>
          <p className="text-xs text-muted-foreground" data-testid="done-base-url">
            {savedBaseUrl ? (
              <>
                Base URL: <code className="break-all">{savedBaseUrl}</code>.
              </>
            ) : (
              // The claim ends the first-run any-address exemption (security.md §5): only these work until a name is added.
              "No base URL yet. Accession now answers at localhost and at local network addresses made of numbers, such as 192.168.1.20; " +
              "an administrator's first sign-in at such an address sets the base URL. To use a name such as nas.local, add it under Settings → Other addresses."
            )}
          </p>
          <Link className="inline-flex min-h-11 items-center self-start text-sm text-muted-foreground underline" to="/settings" replace>
            Check the address settings
          </Link>
        </div>
      )}
    </main>
  );
}
