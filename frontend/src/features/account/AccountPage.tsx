import { useFormRequest } from "@/lib/form-request";
import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { ApiError, NETWORK_ERROR_MESSAGE } from "@/lib/api/client";
import { activityApi } from "@/lib/api/activity";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { DisplayControls } from "@/components/DisplaySheet";
import { useAuth, useLogout } from "@/features/auth/auth";

/** `POST /auth/password` (contract 12.3): no Idempotency-Key; every other session is signed out. */
function PasswordForm() {
  const request = useFormRequest();
  const { busy, error } = request;
  const saved = request.state.status === "saved";
  const fields = request.fields;
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");

  async function submit(e: FormEvent) {
    e.preventDefault();
    const local: Record<string, string> = {};
    if (!current) local["current_password"] = "Enter your current password.";
    if (!next) local["new_password"] = "Enter a new password.";
    else if (next !== confirm) local["confirm"] = "The two new passwords do not match.";
    if (Object.keys(local).length) return request.fail(null, local);
    request.begin();
    try {
      await activityApi.changePassword(current, next);
      request.succeed();
      setCurrent("");
      setNext("");
      setConfirm("");
    } catch (err) {
      if (!(err instanceof ApiError)) request.fail(NETWORK_ERROR_MESSAGE);
      else if (err.status === 429) request.fail(`Too many attempts. Try again${err.retryAfter ? ` in ${Math.ceil(err.retryAfter / 60)} min` : " later"}.`);
      else if (err.code === "VALIDATION_FAILED" && err.fieldIssues.length) {
        const map = issuesToMap(err.fieldIssues);
        request.fail(map.current_password || map.new_password ? null : err.message, map);
      } else request.fail(err.message);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex max-w-md flex-col gap-4" noValidate aria-label="Change password">
      {error && <Alert variant="danger">{error}</Alert>}
      {saved && <Alert>Password changed. Your other devices and browsers were signed out; this one stays signed in.</Alert>}
      <Field label="Current password" error={fields["current_password"]}>
        {(p) => <Input {...p} type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />}
      </Field>
      <Field label="New password" error={fields["new_password"]} hint="A long passphrase is best.">
        {(p) => <Input {...p} type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />}
      </Field>
      <Field label="New password again" error={fields["confirm"]}>
        {(p) => <Input {...p} type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />}
      </Field>
      <Button type="submit" disabled={busy} className="self-start">
        {busy ? "Changing…" : "Change password"}
      </Button>
    </form>
  );
}

export function AccountPage() {
  const { me } = useAuth();
  const logout = useLogout();
  const navigate = useNavigate();
  const request = useFormRequest();
  const u = me?.user;
  const card = "flex min-w-0 flex-col gap-3 rounded-2xl border bg-card p-4";

  async function signOut() {
    if (request.busy) return;
    request.begin();
    // The logout hook clears the local session even if the server is unreachable.
    await logout().catch(() => undefined);
    void navigate("/login", { replace: true });
  }

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <h1 className="font-serif text-2xl">Account</h1>
      {u && (
        <section className={card}>
          <h2 className="font-serif text-xl wrap-anywhere">{u.display_name}</h2>
          <p className="text-sm wrap-anywhere text-muted-foreground">{u.username} · {u.role}</p>
        </section>
      )}
      <section className={card}>
        <h2 className="font-serif text-xl">Display preferences</h2>
        <DisplayControls />
      </section>
      <section className={card}>
        <h2 className="font-serif text-xl">Change password</h2>
        <PasswordForm />
      </section>
      <section className={card} aria-label="Sign out">
        <Button type="button" variant="outline" className="self-start" disabled={request.busy} onClick={() => void signOut()}>
          {request.busy ? "Signing out…" : "Sign out"}
        </Button>
      </section>
    </div>
  );
}
