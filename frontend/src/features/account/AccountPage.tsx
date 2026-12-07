import { useState, type FormEvent } from "react";
import { ApiError, NETWORK_ERROR_MESSAGE } from "@/lib/api/client";
import { activityApi } from "@/lib/api/activity";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { useAuth } from "@/features/auth/auth";

/** `POST /auth/password` (contract 12.3): no Idempotency-Key; every other session is signed out. */
function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [fields, setFields] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(false);
    const local: Record<string, string> = {};
    if (!current) local["current_password"] = "Enter your current password.";
    if (!next) local["new_password"] = "Enter a new password.";
    else if (next !== confirm) local["confirm"] = "The two new passwords do not match.";
    setFields(local);
    if (Object.keys(local).length) return;
    setBusy(true);
    try {
      await activityApi.changePassword(current, next);
      setSaved(true);
      setCurrent("");
      setNext("");
      setConfirm("");
    } catch (err) {
      if (!(err instanceof ApiError)) setError(NETWORK_ERROR_MESSAGE);
      else if (err.status === 429) setError(`Too many attempts. Try again${err.retryAfter ? ` in ${Math.ceil(err.retryAfter / 60)} min` : " later"}.`);
      else if (err.code === "VALIDATION_FAILED" && err.fieldIssues.length) {
        const map = issuesToMap(err.fieldIssues);
        setFields(map);
        if (!map["current_password"] && !map["new_password"]) setError(err.message);
      } else setError(err.message);
    } finally {
      setBusy(false);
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
  const u = me?.user;
  return (
    <div className="flex flex-col gap-6">
      <h1 className="font-serif text-2xl">Account</h1>
      {u && (
        <p className="text-sm">
          Signed in as <span className="font-medium">{u.display_name}</span> ({u.username}) · {u.role}
        </p>
      )}
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Change password</h2>
        <PasswordForm />
      </section>
    </div>
  );
}
