import { useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router";
import { api, ApiError, NETWORK_ERROR_MESSAGE, ok } from "@/lib/api/client";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/field";
import { useAuth, useEstablishSession } from "./auth";
import { setupLinkHash, useSetupStatus } from "@/features/setup/SetupPage";

/** Only same-app absolute paths are accepted as a return target. */
export function safeNext(next: string | null | undefined): string {
  if (next && next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login") && !next.startsWith("/setup")) {
    return next;
  }
  return "/library";
}

export function LoginPage() {
  const { me, loading } = useAuth();
  const status = useSetupStatus();
  const establish = useEstablishSession();
  const location = useLocation();
  const next = safeNext(new URLSearchParams(location.search).get("next"));

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The one-time "base URL derived" notice rides along on the post-login redirect.
  const [notice, setNotice] = useState<{ code: string; base_url: string } | null>(null);

  if (status.data?.setup_required) return <Navigate to={{ pathname: "/setup", hash: setupLinkHash(location.hash) }} replace />;
  if (!loading && me) return <Navigate to={next} replace state={notice ? { notice } : null} />;

  const expired = new URLSearchParams(location.search).get("expired") === "1";

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await ok(api.POST("/api/v1/auth/login", { body: { username: username.trim(), password } }));
      setNotice(res.notice ?? null);
      await establish(res);
      // The render-time <Navigate> above takes over once `me` is in context.
    } catch (err) {
      if (!(err instanceof ApiError)) {
        setError(NETWORK_ERROR_MESSAGE);
        return;
      }
      if (err.status === 401) setError("Username or password is not correct.");
      else if (err.status === 429) setError("Too many attempts. Wait a few minutes and try again.");
      else setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex min-h-dvh max-w-sm flex-col justify-center gap-6 px-4 py-8">
      <h1 className="font-serif text-3xl">Accession</h1>
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {expired && <Alert variant="warning">Your session expired. Sign in again to continue.</Alert>}
        {error && <Alert variant="danger">{error}</Alert>}
        <Field label="Username">
          {(p) => <Input {...p} value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoCapitalize="none" required />}
        </Field>
        <Field label="Password">
          {(p) => <Input {...p} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />}
        </Field>
        <Button type="submit" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </main>
  );
}
