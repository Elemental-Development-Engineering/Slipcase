import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { apiError, loggedIn, mockApi, renderApp } from "./helpers";
import { page } from "./fixtures";
import { activityMe, personView, userView } from "./fixtures-activity";

const people = page([
  personView({ id: "p1", display_name: "Ada", linked_user: { id: "u1", username: "ada" } }),
  personView({ id: "p2", display_name: "Ben", linked_user: { id: "u2", username: "ben" } }),
  personView({ id: "p3", display_name: "Cleo", notes: "Profile only; no login." }),
]);

const admin = { ...loggedIn, "GET /api/v1/people": { body: people }, "GET /api/v1/users": { body: page([userView()]) }, "GET /api/v1/users/u2": { body: userView() } };

describe("people and accounts (admin)", () => {
  it("replaces the whole grant set, with the linked person locked to edit", async () => {
    const api = mockApi({ ...admin, "PUT /api/v1/users/u2/person-access": { body: { ...userView(), warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/settings/users/u2");
    const ben = await screen.findByLabelText("Access to Ben");
    expect(ben).toBeDisabled();
    expect(ben).toHaveValue("edit");
    expect(screen.getByLabelText("Access to Ada")).toHaveValue("none");
    await user.selectOptions(screen.getByLabelText("Access to Cleo"), "view");
    await user.click(screen.getByRole("button", { name: "Save access" }));
    await waitFor(() => expect(api.callsTo("PUT /api/v1/users/u2/person-access")).toHaveLength(1));
    const put = api.callsTo("PUT /api/v1/users/u2/person-access")[0]!;
    expect(put.body).toEqual({
      grants: [
        { person_id: "p2", permission: "edit" },
        { person_id: "p3", permission: "view" },
      ],
    });
    expect(put.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(put.headers.get("Idempotency-Key")).toBeTruthy();
    expect(await screen.findByText("Access saved.")).toBeInTheDocument();
  });

  it("surfaces the last-admin protection on the role field", async () => {
    mockApi({
      ...admin,
      "GET /api/v1/users/u2": { body: userView({ role: "admin" }) },
      "PATCH /api/v1/users/u2": apiError(422, "VALIDATION_FAILED", "Invalid.", { errors: [{ loc: ["body", "role"], code: "last_active_admin", message: "This is the last active admin; promote another admin first." }] }),
    });
    const user = userEvent.setup();
    renderApp("/settings/users/u2");
    await user.selectOptions(await screen.findByLabelText("Role"), "viewer");
    await user.click(screen.getByRole("button", { name: "Save account" }));
    expect(await screen.findByText(/last active admin/)).toBeInTheDocument();
  });

  it("edits role and link as a merge-patch without If-Match, clearing can_review when leaving editor", async () => {
    const api = mockApi({
      ...admin,
      "GET /api/v1/users/u2": { body: userView({ role: "editor", can_review: true }) },
      "PATCH /api/v1/users/u2": { body: { ...userView(), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings/users/u2");
    await user.selectOptions(await screen.findByLabelText("Role"), "viewer");
    await user.selectOptions(screen.getByLabelText("Linked person (their own profile)"), "p3");
    await user.click(screen.getByRole("button", { name: "Save account" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/users/u2")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/users/u2")[0]!;
    expect(patch.body).toEqual({ role: "viewer", can_review: false, person_id: "p3" });
    expect(patch.headers.get("If-Match")).toBeNull();
  });

  it("creates an account with a new person and never sends an Idempotency-Key with a password", async () => {
    const api = mockApi({ ...admin, "POST /api/v1/users": { status: 201, body: { ...userView({ username: "dan" }), warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/settings/people");
    const form = await screen.findByRole("form", { name: "Add an account" });
    await user.type(within(form).getByLabelText("Username"), "dan");
    await user.type(within(form).getByLabelText("Display name"), "Dan");
    await user.type(within(form).getByLabelText("Password"), "a long household passphrase");
    await user.click(within(form).getByRole("button", { name: "Add account" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/users")).toHaveLength(1));
    const post = api.callsTo("POST /api/v1/users")[0]!;
    expect(post.body).toEqual({ username: "dan", display_name: "Dan", password: "a long household passphrase", role: "viewer", can_review: false, create_person: true, person_id: null });
    expect(post.headers.get("Idempotency-Key")).toBeNull();
    expect(post.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(await screen.findByText(/Account dan created/)).toBeInTheDocument();
  });

  it("creates, renames and deactivates people (no If-Match: people have no revision)", async () => {
    const api = mockApi({
      ...admin,
      "POST /api/v1/people": { status: 201, body: { ...personView({ id: "p4", display_name: "Dot" }), warnings: [] } },
      "PATCH /api/v1/people/p3": { body: { ...personView({ id: "p3", display_name: "Cleo", is_active: false }), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings/people");
    const form = await screen.findByRole("form", { name: "Add a person" });
    await user.type(within(form).getByLabelText("Name"), "Dot");
    await user.click(within(form).getByRole("button", { name: "Add person" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/people")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/people")[0]!.body).toEqual({ display_name: "Dot" });
    expect(api.callsTo("POST /api/v1/people")[0]!.headers.get("Idempotency-Key")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Deactivate Cleo" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/people/p3")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/people/p3")[0]!;
    expect(patch.body).toEqual({ is_active: false });
    expect(patch.headers.get("If-Match")).toBeNull();
  });

  it("is admin-only", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "GET /api/v1/search": { body: page([]) } });
    renderApp("/settings/people");
    expect(await screen.findByRole("searchbox")).toBeInTheDocument();
  });
});

describe("password change", () => {
  it("posts without an Idempotency-Key and shows a wrong current password on its field", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: activityMe() },
      "POST /api/v1/auth/password": apiError(422, "VALIDATION_FAILED", "Invalid.", { errors: [{ loc: ["body", "current_password"], code: "invalid_current_password", message: "The current password is wrong." }] }),
    });
    const user = userEvent.setup();
    renderApp("/account");
    await user.type(await screen.findByLabelText("Current password"), "wrong");
    await user.type(screen.getByLabelText("New password"), "an even longer household passphrase");
    await user.type(screen.getByLabelText("New password again"), "an even longer household passphrase");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("The current password is wrong.")).toBeInTheDocument();
    const post = api.callsTo("POST /api/v1/auth/password")[0]!;
    expect(post.body).toEqual({ current_password: "wrong", new_password: "an even longer household passphrase" });
    expect(post.headers.get("Idempotency-Key")).toBeNull();
    expect(post.headers.get("X-CSRF-Token")).toBe("csrf-abc");
  });

  it("says other sessions were signed out on success, and checks the confirmation locally", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: activityMe() }, "POST /api/v1/auth/password": { status: 204 } });
    const user = userEvent.setup();
    renderApp("/account");
    await user.type(await screen.findByLabelText("Current password"), "old one");
    await user.type(screen.getByLabelText("New password"), "new one");
    await user.type(screen.getByLabelText("New password again"), "different");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("The two new passwords do not match.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/auth/password")).toHaveLength(0);
    await user.clear(screen.getByLabelText("New password again"));
    await user.type(screen.getByLabelText("New password again"), "new one");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText(/other devices and browsers were signed out/)).toBeInTheDocument();
  });
});
