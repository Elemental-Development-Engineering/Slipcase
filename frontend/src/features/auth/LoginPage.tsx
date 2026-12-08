import { ServerUnavailable } from "@/components/ServerUnavailable";
import { SlipcaseMark } from "@/components/SlipcaseMark";
import { useReducer, useState, type FormEvent } from "react";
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
  return "/";
}

export function LoginPage() {
  const { me, status: authStatus, retry } = useAuth();
  const status = useSetupStatus(authStatus === "success" && !me);
  const establish = useEstablishSession();
  const location = useLocation();
  const next = safeNext(new URLSearchParams(location.search).get("next"));

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  type Login = { status: "editing" | "submitting" } | { status: "error"; message: string } | { status: "establishing"; notice: { base_url: string } | null };
  const [login, dispatch] = useReducer((_: Login, next: Login) => next, { status: "editing" });
  const busy = login.status === "submitting" || login.status === "establishing";
  const notice = login.status === "establishing" ? login.notice : null;
  const error = login.status === "error" ? login.message : null;

  if (authStatus === "error") return <ServerUnavailable retry={retry} />;
  if (!me && status.isError) return <ServerUnavailable retry={() => void status.refetch()} />;
  if (!me && status.data?.setup_required) return <Navigate to={{ pathname: "/setup", hash: setupLinkHash(location.hash) }} replace />;
  if (me) return <Navigate to={next} replace state={notice ? { notice } : null} />;

  const expired = new URLSearchParams(location.search).get("expired") === "1";

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    dispatch({ status: "submitting" });
    try {
      const res = await ok(api.POST("/api/v1/auth/login", { body: { username: username.trim(), password } }));
      dispatch({ status: "establishing", notice: res.notice ?? null });
      await establish(res);
      // The render-time <Navigate> above takes over once `me` is in context.
    } catch (err) {
      const message = !(err instanceof ApiError) ? NETWORK_ERROR_MESSAGE
        : err.status === 401 ? "Username or password is not correct."
        : err.status === 429 ? "Too many attempts. Wait a few minutes and try again." : err.message;
      dispatch({ status: "error", message });
    }
  }

  return (
    <main className="mx-auto flex min-h-dvh max-w-sm flex-col justify-center px-4 py-8">
      <div className="flex min-w-0 flex-col gap-6 rounded-2xl border bg-card p-6 shadow-sm">
        <header className="flex flex-col items-center gap-2 text-center">
          <SlipcaseMark className="size-10" />
          <h1 className="font-serif text-3xl">Slipcase</h1>
          <p className="text-sm text-muted-foreground">Every copy, accounted for.</p>
        </header>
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
      </div>
    </main>
  );
}
