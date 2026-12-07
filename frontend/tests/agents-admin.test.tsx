import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { loggedIn, mockApi, renderApp } from "./helpers";
import { page } from "./fixtures";
import { personView, userView } from "./fixtures-activity";

const SECRET = "slp_abcdefghij12_SECRETSECRETSECRETSECRETSECRETSECRETSECRETS";

const people = page([
  personView({ id: "p1", display_name: "Ada", linked_user: { id: "u1", username: "ada" } }),
  personView({ id: "p2", display_name: "Ben", linked_user: { id: "u2", username: "ben" } }),
  personView({ id: "p3", display_name: "Cleo" }),
]);
const ada = userView({ id: "u1", username: "ada", display_name: "Ada", role: "admin", person_access: [] });
const ben = userView({ id: "u2", role: "viewer", person_access: [{ person_id: "p2", display_name: "Ben", permission: "edit" }, { person_id: "p3", display_name: "Cleo", permission: "view" }] });

const tokenView = (over: Record<string, unknown> = {}) => ({
  id: "t1",
  name: "malcador",
  description: null,
  public_id: "abcdefghij12",
  status: "ACTIVE",
  sponsor: { id: "u2", username: "ben", is_active: true },
  scopes: ["catalog:read"],
  effective_scopes: ["catalog:read"],
  person_grants: [{ person_id: "p2", display_name: "Ben", permission: "view" }],
  default_person_id: "p2",
  expires_at: null,
  last_used_at: null,
  created_at: "2026-11-08T09:00:00.000Z",
  created_by: "user:ada",
  revoked_at: null,
  ...over,
});

const HERMES = 'mcp_servers:\n  slipcase:\n    url: "https://catalog.example.lan/mcp"\n    headers: { Authorization: "Bearer ${SLIPCASE_TOKEN}" }\n';
const snippets = {
  token_id: "t1",
  name: "malcador",
  base_url: "https://catalog.example.lan",
  base_url_configured: true,
  mcp_url: "https://catalog.example.lan/mcp",
  mcp_enabled: true,
  token_env_var: "SLIPCASE_TOKEN",
  url_env_var: "SLIPCASE_URL",
  tools: ["catalog_search"],
  snippets: [
    { kind: "hermes_http", title: "Hermes (HTTP, recommended)", language: "yaml", target: "~/.hermes/config.yaml", text: HERMES },
    { kind: "slipcasectl_env", title: "Env file (slipcasectl and Hermes)", language: "dotenv", target: "~/.hermes/.env", text: "SLIPCASE_URL=https://catalog.example.lan\nSLIPCASE_TOKEN=paste-the-token-shown-once\n" },
  ],
};

const admin = {
  ...loggedIn,
  "GET /api/v1/people": { body: people },
  "GET /api/v1/users": { body: page([ada, ben]) },
  "GET /api/v1/agent-tokens": { body: page([]) },
  "GET /api/v1/agent-tokens/t1": { body: tokenView() },
  "GET /api/v1/agent-tokens/t1/snippets": { body: snippets },
  "GET /api/v1/agent-tokens/t1/audit-events": { body: page([]) },
};

afterEach(() => {
  // The secret must never reach browser storage.
  expect(JSON.stringify({ ...localStorage })).not.toContain("SECRET");
  expect(JSON.stringify({ ...sessionStorage })).not.toContain("SECRET");
});

describe("Settings -> Agents", () => {
  it("issues a token through the wizard and shows the secret once, with snippets that use the env var", async () => {
    const api = mockApi({ ...admin, "POST /api/v1/agent-tokens": { status: 201, body: { token: SECRET, agent_token: tokenView(), warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/settings/agents");
    expect(await screen.findByText("No agents yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Issue a token" }));
    const form = await screen.findByRole("form", { name: "Issue a token" });
    await user.type(within(form).getByLabelText("Agent name"), "malcador");
    await user.selectOptions(within(form).getByLabelText("Sponsor"), "u2");
    await user.click(within(form).getByRole("button", { name: "Next" }));

    // Ben is a viewer: no catalog writes; read is chosen by default.
    expect(within(form).getByRole("checkbox", { name: /Read the catalog/ })).toBeChecked();
    expect(within(form).getByRole("checkbox", { name: /Change the catalog/ })).toBeDisabled();
    expect(within(form).getByText("Read only")).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Next" }));

    // Grants are capped by Ben's own access: view-only on Cleo, nothing on Ada.
    const cleo = within(form).getByLabelText("Agent access to Cleo");
    expect(within(cleo).getByRole("option", { name: "View and log" })).toBeDisabled();
    expect(within(within(form).getByLabelText("Agent access to Ada")).getByRole("option", { name: "View" })).toBeDisabled();
    await user.selectOptions(within(form).getByLabelText("Agent access to Ben"), "view");
    await user.selectOptions(within(form).getByLabelText("Default person (optional)"), "p2");
    expect(within(form).getByText("Read only: it cannot change anything.")).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Issue token" }));

    await waitFor(() => expect(api.callsTo("POST /api/v1/agent-tokens")).toHaveLength(1));
    const post = api.callsTo("POST /api/v1/agent-tokens")[0]!;
    expect(post.headers.get("Idempotency-Key")).toBeNull();
    expect(post.body).toMatchObject({
      name: "malcador",
      sponsor_user_id: "u2",
      scopes: ["catalog:read"],
      person_grants: [{ person_id: "p2", permission: "view" }],
      default_person_id: "p2",
    });
    expect((post.body as { expires_at: string }).expires_at).toBeTruthy(); // one year by default

    const secret = await screen.findByLabelText("Token (shown once)");
    expect(secret).toHaveValue(SECRET);
    expect(screen.getByText(/shown only this once/)).toBeInTheDocument();
    const snippet = await screen.findByTestId("snippet-text");
    expect(snippet.textContent).toBe(HERMES);
    expect(screen.getByTestId("one-step-hint").textContent).toBe(
      "On the server, ./slipcase agent add <name> --user <account> does all of this in one step (for this agent: ./slipcase agent rotate malcador --user <account>).",
    );
    expect(snippet.textContent).toContain("${SLIPCASE_TOKEN}");
    expect(document.body.textContent).not.toContain(SECRET.slice(17)); // only the input's value holds it
    expect(document.querySelectorAll(`[value="${SECRET}"]`)).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Env file (slipcasectl and Hermes)" }));
    expect(screen.getByTestId("snippet-text").textContent).toContain("SLIPCASE_TOKEN=paste-the-token-shown-once");
    expect(screen.getByTestId("snippet-text").textContent).not.toContain(SECRET);

    await user.click(screen.getByRole("button", { name: "Done, I have stored it" }));
    expect(screen.queryByLabelText("Token (shown once)")).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue(SECRET)).not.toBeInTheDocument();
  });

  it("Enter advances each early step without issuing a token", async () => {
    const api = mockApi(admin);
    const user = userEvent.setup();
    renderApp("/settings/agents");
    await user.click(await screen.findByRole("button", { name: "Issue a token" }));
    const form = within(screen.getByRole("form", { name: "Issue a token" }));
    await user.selectOptions(form.getByLabelText("Sponsor"), "u2");
    await user.type(form.getByLabelText("Agent name"), "reader{Enter}");
    expect(form.getByText(/Step 2 of 3/)).toBeInTheDocument();
    form.getByRole("button", { name: "Next" }).focus();
    await user.keyboard("{Enter}");
    expect(form.getByText(/Step 3 of 3/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/agent-tokens")).toHaveLength(0);
  });

  it("explains how to restore a token marked Needs rotation", async () => {
    mockApi({ ...admin, "GET /api/v1/agent-tokens/t1": { body: tokenView({ status: "NEEDS_ROTATION" }) } });
    renderApp("/settings/agents/t1");
    expect(await screen.findByText("Needs rotation")).toBeInTheDocument();
    expect(screen.getByText(/give the new secret to the agent/)).toBeInTheDocument();
  });

  it("revokes only after confirmation, with the reason", async () => {
    const api = mockApi({ ...admin, "POST /api/v1/agent-tokens/t1/revoke": { body: { ...tokenView({ status: "REVOKED", revoked_at: "2026-11-08T10:00:00.000Z" }), warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/settings/agents/t1");
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    let dialog = screen.getByRole("dialog", { name: "Revoke malcador?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/agent-tokens/t1/revoke")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Revoke" }));
    dialog = screen.getByRole("dialog", { name: "Revoke malcador?" });
    await user.type(within(dialog).getByLabelText(/Reason/), "lost laptop");
    await user.click(within(dialog).getByRole("button", { name: "Revoke token" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/agent-tokens/t1/revoke")).toHaveLength(1));
    const call = api.callsTo("POST /api/v1/agent-tokens/t1/revoke")[0]!;
    expect(call.body).toEqual({ reason: "lost laptop" });
    expect(call.headers.get("Idempotency-Key")).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("rotates after confirmation and shows the new secret once, without an Idempotency-Key", async () => {
    const api = mockApi({ ...admin, "POST /api/v1/agent-tokens/t1/rotate": { body: { token: SECRET, agent_token: tokenView({ public_id: "abcdefghij12" }), warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/settings/agents/t1");
    await user.click(await screen.findByRole("button", { name: "Rotate token" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Rotate now" }));
    expect(await screen.findByLabelText("Token (shown once)")).toHaveValue(SECRET);
    expect(api.callsTo("POST /api/v1/agent-tokens/t1/rotate")[0]!.headers.get("Idempotency-Key")).toBeNull();
  });

  it("edits grants and the default person as a partial patch", async () => {
    const api = mockApi({ ...admin, "PATCH /api/v1/agent-tokens/t1": { body: { ...tokenView(), warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/settings/agents/t1");
    const form = await screen.findByRole("form", { name: "Edit agent" });
    await user.selectOptions(within(form).getByLabelText("Agent access to Cleo"), "view");
    await user.selectOptions(within(form).getByLabelText("Agent access to Ben"), "none"); // drops the default person too
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/agent-tokens/t1")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/agent-tokens/t1")[0]!;
    expect(patch.body).toEqual({ person_grants: [{ person_id: "p3", permission: "view" }], default_person_id: null });
    expect(patch.headers.get("If-Match")).toBeNull();
    expect(await screen.findByText(/new permissions on its next request/)).toBeInTheDocument();
  });

  it("shows field errors from the server, e.g. a grant beyond the sponsor", async () => {
    mockApi({
      ...admin,
      "PATCH /api/v1/agent-tokens/t1": {
        status: 422,
        body: { error: { code: "VALIDATION_FAILED", message: "Invalid.", details: { errors: [{ loc: ["body", "person_grants", 0], code: "grant_exceeds_sponsor", message: "The sponsor does not have this access to the person." }] }, hint: null, request_id: "r" } },
      },
    });
    const user = userEvent.setup();
    renderApp("/settings/agents/t1");
    const form = await screen.findByRole("form", { name: "Edit agent" });
    await user.selectOptions(within(form).getByLabelText("Agent access to Cleo"), "view");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("The sponsor does not have this access to the person.")).toBeInTheDocument();
  });
});
