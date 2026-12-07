import { useId, useRef, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey } from "@/lib/api/client";
import { activityApi, type Permission, type PersonView, type Role, type UserCreate, type UserPatch, type UserView } from "@/lib/api/activity";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field, issuesToMap } from "@/components/field";
import { meKey, useAuth } from "@/features/auth/auth";
import { tapLink } from "@/lib/utils";

const ROLES: { value: Role; label: string; hint: string }[] = [
  { value: "viewer", label: "Viewer", hint: "Browses the catalog and logs their own activity." },
  { value: "editor", label: "Editor", hint: "Also adds and edits titles, copies and photos." },
  { value: "admin", label: "Admin", hint: "Also manages settings, people, accounts and access." },
];
const roleLabel = (r: Role) => ROLES.find((x) => x.value === r)?.label ?? r;

const PEOPLE_KEY = ["people", "admin"] as const;
const USERS_KEY = ["users"] as const;

/** People, accounts and grants feed the profile switch everywhere, so refresh all of them. */
async function refreshPeople(qc: QueryClient) {
  await Promise.all([
    qc.invalidateQueries({ queryKey: ["people"] }),
    qc.invalidateQueries({ queryKey: USERS_KEY }),
    qc.invalidateQueries({ queryKey: ["user"] }),
    qc.invalidateQueries({ queryKey: ["reference-data"] }),
    qc.invalidateQueries({ queryKey: ["activity"] }),
    qc.invalidateQueries({ queryKey: meKey }),
  ]);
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

/** Busy state, failure, and one Idempotency-Key per logical submission (none for password routes). */
function useAdminSave() {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const keys = useRef(new SubmissionKey());
  async function save<T>(payload: unknown, run: (idem: { "Idempotency-Key": string }) => Promise<T>): Promise<T | null> {
    setBusy(true);
    setFailure(null);
    try {
      const out = await run(keys.current.for(payload));
      keys.current.reset();
      return out;
    } catch (e) {
      setFailure(toFailure(e));
      return null;
    } finally {
      setBusy(false);
    }
  }
  return { busy, failure, save, clear: () => setFailure(null) };
}

/* ------------------------------------- People ------------------------------------- */

function PersonRow({ p }: { p: PersonView }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(p.display_name);
  const [notes, setNotes] = useState(p.notes ?? "");
  const s = useAdminSave();

  async function rename(e: FormEvent) {
    e.preventDefault();
    const body = {
      ...(name.trim() !== p.display_name && { display_name: name.trim() }),
      ...((notes.trim() || null) !== p.notes && { notes: notes.trim() || null }),
    };
    if (Object.keys(body).length === 0) return setEditing(false);
    const res = await s.save({ id: p.id, body }, (idem) => activityApi.patchPerson(p.id, body, idem));
    if (res) {
      setEditing(false);
      await refreshPeople(qc);
    }
  }
  async function setActive(is_active: boolean) {
    const body = { is_active };
    if (await s.save({ id: p.id, body }, (idem) => activityApi.patchPerson(p.id, body, idem))) await refreshPeople(qc);
  }

  return (
    <li className="flex flex-col gap-2 rounded-md border bg-card p-3">
      {editing ? (
        <form onSubmit={(e) => void rename(e)} className="flex flex-col gap-3" noValidate aria-label={`Rename ${p.display_name}`}>
          {s.failure?.message && <Alert variant="danger">{s.failure.message}</Alert>}
          <Field label="Name" error={s.failure?.fields["display_name"]}>
            {(f) => <Input {...f} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}
          </Field>
          <Field label="Notes (admins only)" error={s.failure?.fields["notes"]}>
            {(f) => <Textarea {...f} value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={1000} />}
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={s.busy}>
              Save
            </Button>
            <Button type="button" variant="outline" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : (
        <>
          <div>
            <p className="font-medium">
              {p.display_name}
              {!p.is_active && <span className="ml-2 rounded bg-muted px-1.5 text-xs font-normal">Inactive</span>}
            </p>
            <p className="text-sm text-muted-foreground">{p.linked_user ? `Account: ${p.linked_user.username}` : "Profile only, no login"}</p>
            {p.notes && <p className="text-sm text-muted-foreground">{p.notes}</p>}
          </div>
          {s.failure && <Alert variant="danger">{s.failure.message ?? Object.values(s.failure.fields).join(" ")}</Alert>}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => setEditing(true)} aria-label={`Rename ${p.display_name}`}>
              Rename
            </Button>
            <Button size="sm" variant="outline" disabled={s.busy} onClick={() => void setActive(!p.is_active)} aria-label={`${p.is_active ? "Deactivate" : "Reactivate"} ${p.display_name}`}>
              {p.is_active ? "Deactivate" : "Reactivate"}
            </Button>
          </div>
        </>
      )}
    </li>
  );
}

function CreatePersonForm() {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const s = useAdminSave();
  async function submit(e: FormEvent) {
    e.preventDefault();
    const body = { display_name: name.trim(), ...(notes.trim() && { notes: notes.trim() }) };
    if (await s.save(body, (idem) => activityApi.createPerson(body, idem))) {
      setName("");
      setNotes("");
      await refreshPeople(qc);
    }
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 rounded-md border p-3" noValidate aria-label="Add a person">
      <h3 className="font-medium">Add a person without a login</h3>
      <p className="text-sm text-muted-foreground">For a child or anyone whose reading you log for them.</p>
      {s.failure?.message && <Alert variant="danger">{s.failure.message}</Alert>}
      <Field label="Name" error={s.failure?.fields["display_name"]}>
        {(f) => <Input {...f} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}
      </Field>
      <Field label="Notes (optional, admins only)" error={s.failure?.fields["notes"]}>
        {(f) => <Textarea {...f} value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={1000} />}
      </Field>
      <Button type="submit" disabled={s.busy || !name.trim()} className="self-start">
        Add person
      </Button>
    </form>
  );
}

/* ------------------------------------- Users ------------------------------------- */

function CreateUserForm({ people }: { people: PersonView[] }) {
  const qc = useQueryClient();
  const [f, setF] = useState({ username: "", display_name: "", password: "", role: "viewer" as Role, can_review: false, link: "create" as "create" | "existing" | "none", person_id: "" });
  const [created, setCreated] = useState<string | null>(null);
  const s = useAdminSave();
  const unlinked = people.filter((p) => p.is_active && !p.linked_user);
  const linkId = useId();

  async function submit(e: FormEvent) {
    e.preventDefault();
    setCreated(null);
    const body: UserCreate = {
      username: f.username.trim(),
      display_name: f.display_name.trim(),
      password: f.password,
      role: f.role,
      can_review: f.role === "editor" && f.can_review,
      create_person: f.link === "create",
      person_id: f.link === "existing" && f.person_id ? f.person_id : null,
    };
    // Password-bearing: no Idempotency-Key (A20), so the save key is unused here.
    const res = await s.save(null, () => activityApi.createUser(body));
    if (res) {
      setCreated(res.username);
      setF({ ...f, username: "", display_name: "", password: "", can_review: false, person_id: "" });
      await refreshPeople(qc);
    }
  }
  const err = s.failure?.fields ?? {};
  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 rounded-md border p-3" noValidate aria-label="Add an account">
      <h3 className="font-medium">Add an account</h3>
      {s.failure?.message && <Alert variant="danger">{s.failure.message}</Alert>}
      {created && <Alert>Account {created} created. Give them the password in person.</Alert>}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Username" error={err["username"]}>
          {(p) => <Input {...p} autoComplete="off" autoCapitalize="none" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} />}
        </Field>
        <Field label="Display name" error={err["display_name"]}>
          {(p) => <Input {...p} value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} />}
        </Field>
        <Field label="Password" error={err["password"]} hint="They can change it under Account.">
          {(p) => <Input {...p} type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} />}
        </Field>
        <Field label="Role" error={err["role"]} hint={ROLES.find((r) => r.value === f.role)?.hint}>
          {(p) => (
            <Select {...p} value={f.role} onChange={(e) => setF({ ...f, role: e.target.value as Role })}>
              {ROLES.map((r) => (
                <option key={r.value} value={r.value}>
                  {r.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      {f.role === "editor" && (
        <label className="flex min-h-11 items-center gap-3 text-sm">
          <input type="checkbox" className="size-5" checked={f.can_review} onChange={(e) => setF({ ...f, can_review: e.target.checked })} />
          Can approve proposed changes
        </label>
      )}
      {err["can_review"] && <p className="text-sm text-danger">{err["can_review"]}</p>}
      <fieldset className="flex flex-col gap-1">
        <legend className="mb-1 text-sm font-medium">Reading profile</legend>
        {(
          [
            ["create", "Create a person with the same name"],
            ["existing", "Link an existing person"],
            ["none", "No profile (an account that logs no activity)"],
          ] as const
        ).map(([v, label]) => (
          <label key={v} className="flex min-h-11 items-center gap-3 text-sm">
            <input type="radio" name={linkId} className="size-5" checked={f.link === v} onChange={() => setF({ ...f, link: v })} />
            {label}
          </label>
        ))}
      </fieldset>
      {f.link === "existing" && (
        <Field label="Person" error={err["person_id"]}>
          {(p) => (
            <Select {...p} value={f.person_id} onChange={(e) => setF({ ...f, person_id: e.target.value })}>
              <option value="">Choose a person</option>
              {unlinked.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.display_name}
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
      {(err["create_person"] || err["person_id"]) && f.link !== "existing" && <p className="text-sm text-danger">{err["create_person"] ?? err["person_id"]}</p>}
      <Button type="submit" disabled={s.busy} className="self-start">
        Add account
      </Button>
    </form>
  );
}

/** Admin: people (profiles), accounts and who may see whose activity (contract 12.2, 12.3). */
export function PeopleAdminPage() {
  const people = useQuery({ queryKey: PEOPLE_KEY, queryFn: () => activityApi.listPeople(true), retry: false });
  const users = useQuery({ queryKey: USERS_KEY, queryFn: () => activityApi.listUsers(), retry: false });
  return (
    <div className="flex flex-col gap-8">
      <Link to="/settings" className="inline-flex min-h-11 items-center self-start text-sm text-muted-foreground underline">
        Settings
      </Link>
      <h1 className="font-serif text-2xl">People and accounts</h1>
      <p className="max-w-prose text-sm text-muted-foreground">
        A person is whose reading and viewing is tracked; an account is a login. Each person's history is private: only admins and the accounts you grant access to can see it.
      </p>
      <section className="flex flex-col gap-3" aria-label="People">
        <h2 className="text-lg font-medium">People</h2>
        {people.isError && <Alert variant="danger">Could not load people.</Alert>}
        {people.data && (
          <ul className="grid gap-3 sm:grid-cols-2">
            {people.data.items.map((p) => (
              <PersonRow key={p.id} p={p} />
            ))}
          </ul>
        )}
        <CreatePersonForm />
      </section>
      <section className="flex flex-col gap-3" aria-label="Accounts">
        <h2 className="text-lg font-medium">Accounts</h2>
        {users.isError && <Alert variant="danger">Could not load accounts.</Alert>}
        {users.data && (
          <ul className="flex flex-col gap-2">
            {users.data.items.map((u) => (
              <li key={u.id} className="rounded-md border bg-card p-3 text-sm">
                <Link className={`${tapLink} font-medium`} to={`/settings/users/${u.id}`}>
                  {u.display_name} ({u.username})
                </Link>
                <p className="text-muted-foreground">
                  {roleLabel(u.role)}
                  {u.can_review ? ", can approve changes" : ""}
                  {u.is_active ? "" : " · Disabled"} · {u.person ? `Profile: ${u.person.display_name}` : "No profile"}
                  {u.role !== "admin" && ` · Sees ${u.person_access.length} ${u.person_access.length === 1 ? "profile" : "profiles"}`}
                </p>
              </li>
            ))}
          </ul>
        )}
        <CreateUserForm people={people.data?.items ?? []} />
      </section>
    </div>
  );
}

/* ---------------------------------- One user ---------------------------------- */

function UserEditForm({ user, people, saved, onSaved }: { user: UserView; people: PersonView[]; saved: boolean; onSaved: (v: boolean) => void }) {
  const qc = useQueryClient();
  const { me } = useAuth();
  const initial = { display_name: user.display_name, role: user.role, can_review: user.can_review, is_active: user.is_active, person_id: user.person?.id ?? "" };
  const [f, setF] = useState(initial);
  const s = useAdminSave();
  const self = me?.user?.id === user.id;
  const linkable = people.filter((p) => (p.is_active && !p.linked_user) || p.id === user.person?.id);

  async function submit(e: FormEvent) {
    e.preventDefault();
    onSaved(false);
    const body: UserPatch = {};
    if (f.display_name.trim() !== initial.display_name) body.display_name = f.display_name.trim();
    if (f.role !== initial.role) body.role = f.role;
    const review = f.role === "editor" && f.can_review;
    // Leaving the editor role clears can_review only when the same patch says so (contract 12.3).
    if (review !== initial.can_review) body.can_review = review;
    if (f.is_active !== initial.is_active) body.is_active = f.is_active;
    if (f.person_id !== initial.person_id) body.person_id = f.person_id || null;
    if (Object.keys(body).length === 0) return;
    if (await s.save({ id: user.id, body }, (idem) => activityApi.patchUser(user.id, body, idem))) {
      onSaved(true);
      await refreshPeople(qc);
    }
  }
  const err = s.failure?.fields ?? {};
  return (
    <form onSubmit={(e) => void submit(e)} className="flex max-w-xl flex-col gap-3" noValidate aria-label="Edit account">
      {s.failure?.message && <Alert variant="danger">{s.failure.message}</Alert>}
      {saved && <Alert>Saved.</Alert>}
      <Field label="Display name" error={err["display_name"]}>
        {(p) => <Input {...p} value={f.display_name} onChange={(e) => setF({ ...f, display_name: e.target.value })} />}
      </Field>
      <Field label="Role" error={err["role"]} hint={ROLES.find((r) => r.value === f.role)?.hint}>
        {(p) => (
          <Select {...p} value={f.role} onChange={(e) => setF({ ...f, role: e.target.value as Role })}>
            {ROLES.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      {f.role === "editor" && (
        <label className="flex min-h-11 items-center gap-3 text-sm">
          <input type="checkbox" className="size-5" checked={f.can_review} onChange={(e) => setF({ ...f, can_review: e.target.checked })} />
          Can approve proposed changes
        </label>
      )}
      {err["can_review"] && <p className="text-sm text-danger">{err["can_review"]}</p>}
      <label className="flex min-h-11 items-center gap-3 text-sm">
        <input type="checkbox" className="size-5" checked={f.is_active} onChange={(e) => setF({ ...f, is_active: e.target.checked })} />
        Account enabled
      </label>
      {!f.is_active && initial.is_active && (
        <p className="text-sm text-danger">Disabling signs them out everywhere and stops their agent tokens. {self ? "This is your own account." : ""}</p>
      )}
      {err["is_active"] && <p className="text-sm text-danger">{err["is_active"]}</p>}
      <Field label="Linked person (their own profile)" error={err["person_id"]} hint="Their linked person always keeps edit access.">
        {(p) => (
          <Select {...p} value={f.person_id} onChange={(e) => setF({ ...f, person_id: e.target.value })}>
            <option value="">None</option>
            {linkable.map((x) => (
              <option key={x.id} value={x.id}>
                {x.display_name}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Button type="submit" disabled={s.busy} className="self-start">
        {s.busy ? "Saving…" : "Save account"}
      </Button>
    </form>
  );
}

type Choice = "none" | Permission;

/**
 * Whose activity this account may see or log. Saving replaces the whole set
 * (`PUT /users/{id}/person-access`); the linked person is fixed at edit (A3).
 */
export function GrantsEditor({ user, people, saved, onSaved }: { user: UserView; people: PersonView[]; saved: boolean; onSaved: (v: boolean) => void }) {
  const qc = useQueryClient();
  const linked = user.person?.id ?? null;
  const initial = (): Record<string, Choice> => {
    const out: Record<string, Choice> = {};
    for (const p of people) out[p.id] = "none";
    for (const g of user.person_access) out[g.person_id] = g.permission;
    if (linked) out[linked] = "edit";
    return out;
  };
  const [grants, setGrants] = useState<Record<string, Choice>>(initial);
  const s = useAdminSave();

  async function submit(e: FormEvent) {
    e.preventDefault();
    onSaved(false);
    const body = Object.entries(grants)
      .filter(([, v]) => v !== "none")
      .map(([person_id, permission]) => ({ person_id, permission: permission as Permission }))
      .sort((a, b) => a.person_id.localeCompare(b.person_id));
    if (await s.save({ id: user.id, body }, (idem) => activityApi.putPersonAccess(user.id, body, idem))) {
      onSaved(true);
      await refreshPeople(qc);
    }
  }
  return (
    <form onSubmit={(e) => void submit(e)} className="flex max-w-xl flex-col gap-3" noValidate aria-label="Profile access">
      {user.role === "admin" && <Alert>Admins see and edit every profile. These choices only matter if the role changes.</Alert>}
      {s.failure && <Alert variant="danger">{s.failure.message ?? Object.values(s.failure.fields).join(" ")}</Alert>}
      {saved && <Alert>Access saved.</Alert>}
      {people.length === 0 && <p className="text-sm text-muted-foreground">No people yet.</p>}
      <ul className="flex flex-col gap-2">
        {people.map((p) => {
          const locked = p.id === linked;
          return (
            <li key={p.id} className="grid grid-cols-[1fr_auto] items-center gap-2 rounded-md border bg-card p-2">
              <span className="text-sm">
                {p.display_name}
                {!p.is_active && <span className="text-muted-foreground"> (inactive)</span>}
                {locked && <span className="block text-xs text-muted-foreground">Their own profile: always edit</span>}
              </span>
              <Select
                aria-label={`Access to ${p.display_name}`}
                className="w-auto"
                value={grants[p.id] ?? "none"}
                disabled={locked}
                onChange={(e) => setGrants({ ...grants, [p.id]: e.target.value as Choice })}
              >
                <option value="none">No access</option>
                <option value="view">Can view</option>
                <option value="edit">Can view and log</option>
              </Select>
            </li>
          );
        })}
      </ul>
      <Button type="submit" disabled={s.busy} className="self-start">
        {s.busy ? "Saving…" : "Save access"}
      </Button>
    </form>
  );
}

export function UserAdminPage() {
  const { id = "" } = useParams();
  const user = useQuery({ queryKey: ["user", id], queryFn: () => activityApi.getUser(id), retry: false });
  const people = useQuery({ queryKey: PEOPLE_KEY, queryFn: () => activityApi.listPeople(true), retry: false });
  // Lives here: a save refetches the user, which remounts the forms with the new values.
  const [saved, setSaved] = useState<"account" | "access" | null>(null);
  if (user.isPending || people.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (user.isError || people.isError) {
    const missing = user.error instanceof ApiError && user.error.status === 404;
    return (
      <Alert variant="danger">
        {missing ? "That account does not exist." : "Could not load this account."}{" "}
        <Link className={tapLink} to="/settings/people">
          Back to people and accounts
        </Link>
      </Alert>
    );
  }
  const u = user.data;
  const stamp = JSON.stringify([u.role, u.person?.id, u.person_access, people.data.items.map((p) => p.id)]);
  return (
    <div className="flex flex-col gap-8">
      <Link to="/settings/people" className="inline-flex min-h-11 items-center self-start text-sm text-muted-foreground underline">
        People and accounts
      </Link>
      <h1 className="font-serif text-2xl">
        {u.display_name} ({u.username})
      </h1>
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Account</h2>
        <UserEditForm key={JSON.stringify(u)} user={u} people={people.data.items} saved={saved === "account"} onSaved={(v) => setSaved(v ? "account" : null)} />
      </section>
      <section className="flex flex-col gap-3">
        <h2 className="text-lg font-medium">Profile access</h2>
        <p className="max-w-prose text-sm text-muted-foreground">Whose reading and viewing history this account may see, or see and log. Their agents never get more than this.</p>
        <GrantsEditor key={stamp} user={u} people={people.data.items} saved={saved === "access"} onSaved={(v) => setSaved(v ? "access" : null)} />
      </section>
    </div>
  );
}
