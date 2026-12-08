import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Schemas } from "@/lib/api/client";
import { apiError, loggedIn, mockApi, meBody, openMore, renderApp, settingsBody, settingsServer } from "./helpers";
import { alwaysAllowedHost, removalLocksOut } from "@/features/settings/OtherAddresses";

describe("removalLocksOut (names compared the way the server's normalize_host does)", () => {
  const none = { baseHost: null, envHosts: [] };
  it("a trailing dot in the address bar is the same name as the stored entry", () => {
    expect(removalLocksOut("nas.lan", "nas.lan.", none)).toBe(true);
    expect(removalLocksOut("nas.lan", "NAS.LAN.", none)).toBe(true);
    expect(removalLocksOut("books.lan", "nas.lan.", none)).toBe(false);
  });
  it("the base URL host matches with or without the trailing dot", () => {
    expect(removalLocksOut("nas.lan", "nas.lan.", { ...none, baseHost: "nas.lan" })).toBe(false);
    expect(removalLocksOut("nas.lan", "nas.lan", { ...none, baseHost: "nas.lan." })).toBe(false);
    expect(alwaysAllowedHost("localhost.", none)).toBe(true);
  });
  it("a private IP with a trailing dot is not one the server always takes (it judges the literal)", () => {
    expect(alwaysAllowedHost("192.168.1.20.", none)).toBe(false);
    expect(removalLocksOut("192.168.1.20", "192.168.1.20.", none)).toBe(true);
  });
});

describe("alwaysAllowedHost (the server's rules without Other addresses, security.md §5)", () => {
  const none = { baseHost: null, envHosts: [] };
  it.each([
    "localhost",
    "127.0.0.1",
    "127.4.5.6",
    "[::1]",
    "10.0.0.7",
    "172.16.0.1",
    "172.31.255.254",
    "192.168.1.20",
    "100.64.0.1",
    "100.127.255.254",
    "169.254.3.4",
    "[fd12:3456::1]",
    "[fe80::1]",
  ])("%s always works", (host) => expect(alwaysAllowedHost(host, none)).toBe(true));

  // The server takes only "localhost" itself (not *.localhost); a short first IPv6 group such as fd1 is 0x0fd1, not unique-local.
  it.each(["nas.local", "app.localhost", "8.8.8.8", "172.32.0.1", "100.128.0.1", "192.169.1.1", "[2001:db8::1]", "[fd1::1]", "box.tail1234.ts.net"])(
    "%s depends on the list",
    (host) => expect(alwaysAllowedHost(host, none)).toBe(false),
  );

  it("the base URL host, ALLOWED_HOSTS also keep a name working", () => {
    expect(alwaysAllowedHost("nas.local", { ...none, baseHost: "nas.local" })).toBe(true);
    expect(alwaysAllowedHost("NAS.local", { ...none, envHosts: ["nas.local"] })).toBe(true);
  });
});

const unset = settingsBody(null, "unset");

describe("settings", () => {
  it("keeps named tab panels in sync with the selected settings category", async () => {
    mockApi(loggedIn);
    const user = userEvent.setup();
    renderApp("/settings");
    expect(await screen.findByRole("tabpanel", { name: "General" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Manage people and accounts" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "People & Agents" }));
    const people = screen.getByRole("tabpanel", { name: "People & Agents" });
    expect(within(people).getByRole("link", { name: "Manage agents and tokens" })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Backups" }));
    expect(await within(screen.getByRole("tabpanel", { name: "Backups" })).findByRole("button", { name: "Back up now" })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "Display" }));
    expect(within(screen.getByRole("tabpanel", { name: "Display" })).getByRole("button", { name: "System" })).toBeVisible();
  });

  it("selects Metadata & AI when a provider notice links to the metadata sources anchor", async () => {
    mockApi(loggedIn);
    const user = userEvent.setup();
    renderApp("/settings?tab=general#metadata-sources");
    expect(await screen.findByRole("tab", { name: "Metadata & AI", selected: true })).toBeVisible();
    const metadata = screen.getByRole("tabpanel", { name: "Metadata & AI" });
    expect(metadata.querySelector("#metadata-sources")).toBeVisible();
    expect(within(metadata).getByRole("region", { name: "AI assistance" })).toBeVisible();
    await user.click(screen.getByRole("tab", { name: "General" }));
    expect(screen.getByRole("tabpanel", { name: "General" })).toBeVisible();
    expect(metadata).not.toBeVisible();
  });

  it("shows the no-base-URL banner and confirms an origin change", async () => {
    let first = true;
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: unset },
      "PATCH /api/v1/settings": () => {
        if (first) {
          first = false;
          return apiError(422, "VALIDATION_FAILED", "mismatch", { reason: "base_url_origin_mismatch" });
        }
        return { body: { ...settingsBody("https://other.example.org", "database"), warnings: [] } };
      },
    });
    const user = userEvent.setup();
    renderApp("/library");
    expect(await screen.findByText(/No base URL is configured yet/)).toBeInTheDocument();

    await openMore(user);
    await user.click(screen.getByRole("link", { name: "Settings" }));
    const field = await screen.findByLabelText("Base URL");
    await user.clear(field);
    await user.type(field, "https://other.example.org");
    await user.click(screen.getByRole("button", { name: "Save base URL" }));
    await user.click(await screen.findByRole("button", { name: "Save it anyway" }));

    expect(await screen.findByText("Base URL saved.")).toBeInTheDocument();
    const patches = api.callsTo("PATCH /api/v1/settings");
    expect(patches[0]?.body).toEqual({ base_url: "https://other.example.org", confirm_origin_change: false });
    expect(patches[1]?.body).toEqual({ base_url: "https://other.example.org", confirm_origin_change: true });
    expect(patches[1]?.headers.get("X-CSRF-Token")).toBe("csrf-abc");
  });

  it("renders env-set values as read-only", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: settingsBody("https://env.example.lan", "env") },
    });
    renderApp("/settings");
    const field = await screen.findByLabelText("Base URL");
    expect(field).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save base URL" })).not.toBeInTheDocument();
  });

  it("shows the field error for an invalid base URL and never sends If-Match", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: unset },
      "PATCH /api/v1/settings": apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
        errors: [{ loc: ["body", "base_url"], code: "invalid_base_url", message: "The base URL must not contain a path." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/settings");
    const field = await screen.findByLabelText("Base URL");
    await user.clear(field);
    await user.type(field, "https://catalog.example.lan/app");
    await user.click(screen.getByRole("button", { name: "Save base URL" }));
    expect(await screen.findByText("The base URL must not contain a path.")).toBeInTheDocument();
    const patch = api.callsTo("PATCH /api/v1/settings")[0]!;
    expect(patch.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(patch.headers.get("If-Match")).toBeNull();
  });

  it("edits the time zone with CSRF and an idempotency key", async () => {
    const api = mockApi({
      ...loggedIn,
      "PATCH /api/v1/settings": () => {
        const b = settingsBody("https://catalog.example.lan", "database");
        return { body: { ...b, timezone: { ...b.timezone, value: "Europe/Berlin", source: "database" }, warnings: [] } };
      },
    });
    const user = userEvent.setup();
    renderApp("/settings");
    const field = await screen.findByLabelText("Time zone");
    expect(field).toHaveValue("UTC");
    await user.clear(field);
    await user.type(field, "Europe/Berlin");
    await user.click(screen.getByRole("button", { name: "Save time zone" }));
    expect(await screen.findByText("Time zone saved.")).toBeInTheDocument();
    const patch = api.callsTo("PATCH /api/v1/settings")[0]!;
    expect(patch.body).toEqual({ timezone: "Europe/Berlin", confirm_origin_change: false });
    expect(patch.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(patch.headers.get("Idempotency-Key")).toBeTruthy();
  });

  it("keeps 'Time zone saved.' on screen, announced, after the settings refetch returns the new value", async () => {
    const server = settingsServer();
    mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    const { qc } = renderApp("/settings");
    const field = await screen.findByLabelText("Time zone");
    await user.clear(field);
    await user.type(field, "Europe/Berlin");
    await user.click(screen.getByRole("button", { name: "Save time zone" }));
    await waitFor(() => expect(server.state.timezone.value).toBe("Europe/Berlin"));
    const status = await screen.findByText("Time zone saved.");
    // Let the refetch land; the confirmation must survive it.
    await waitFor(() => expect(screen.getByLabelText("Time zone")).toHaveValue("Europe/Berlin"));
    await waitFor(() => expect(qc.isFetching()).toBe(0));
    expect(screen.getByText("Time zone saved.")).toBeInTheDocument();
    expect(status.closest("[role=status]")).not.toBeNull();
  });

  it("keeps 'Base URL saved.' on screen after the refetch returns the new value", async () => {
    const server = settingsServer();
    mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    const { qc } = renderApp("/settings");
    const field = await screen.findByLabelText("Base URL");
    await user.clear(field);
    await user.type(field, "https://catalog.example.lan:8443");
    await user.click(screen.getByRole("button", { name: "Save base URL" }));
    await waitFor(() => expect(server.state.base_url.value).toBe("https://catalog.example.lan:8443"));
    await screen.findByText("Base URL saved.");
    await waitFor(() => expect(qc.isFetching()).toBe(0));
    expect(screen.getByText("Base URL saved.")).toBeInTheDocument();
    expect(screen.getByLabelText("Base URL")).toHaveValue("https://catalog.example.lan:8443");
  });

  it("shows the field error for an unknown time zone", async () => {
    mockApi({
      ...loggedIn,
      "PATCH /api/v1/settings": apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
        errors: [{ loc: ["body", "timezone"], code: "invalid_timezone", message: "Unknown time zone 'Mars/Base'." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/settings");
    const field = await screen.findByLabelText("Time zone");
    await user.clear(field);
    await user.type(field, "Mars/Base");
    await user.click(screen.getByRole("button", { name: "Save time zone" }));
    expect(await screen.findByText("Unknown time zone 'Mars/Base'.")).toBeInTheDocument();
    expect(field).toHaveAttribute("aria-invalid", "true");
  });

  it("shows a TZ time zone as read-only", async () => {
    const b = settingsBody("https://catalog.example.lan", "database");
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: { ...b, timezone: { value: "Asia/Tokyo", source: "env" as const, read_only: true, env_var: "TZ" } } },
    });
    renderApp("/settings");
    const field = await screen.findByLabelText("Time zone");
    expect(field).toHaveValue("Asia/Tokyo");
    expect(field).toBeDisabled();
    expect(screen.getByText("Set by the TZ environment variable, so it cannot be changed here.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save time zone" })).not.toBeInTheDocument();
  });

  it("hides admin UI from non-admins", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: { ...meBody, user: { ...meBody.user, role: "editor" } } },
      "GET /api/v1/search": { body: { items: [], total: 0, limit: 50, offset: 0 } },
    });
    renderApp("/settings");
    expect(await screen.findByRole("searchbox")).toBeInTheDocument(); // redirected to the library
    await openMore(userEvent.setup());
    expect(screen.getByRole("link", { name: "Account" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
  });
});

describe("metadata sources", () => {
  type Provider = Schemas["ProviderSetting"];
  const withProviders = (fn: (p: Provider[]) => Provider[]) => {
    const b = settingsBody("https://catalog.example.lan", "database");
    return { ...b, providers: fn(b.providers) };
  };

  it("toggling a provider sends the merge-patch body with CSRF and an idempotency key", async () => {
    const api = mockApi({
      ...loggedIn,
      "PATCH /api/v1/settings": { body: { ...settingsBody("https://catalog.example.lan", "database"), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.click(await screen.findByRole("switch", { name: /Use The Movie Database/ }));
    const patch = api.callsTo("PATCH /api/v1/settings")[0]!;
    expect(patch.body).toEqual({ providers: { tmdb: { enabled: true } }, confirm_origin_change: false });
    expect(patch.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(patch.headers.get("Idempotency-Key")).toBeTruthy();
  });

  it("disables the switch and explains when PROVIDERS_ENABLED sets the list", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: withProviders((ps) => ps.map((p) => ({ ...p, read_only: true, source: "env" as const }))) },
    });
    renderApp("/settings?tab=metadata");
    const sw = await screen.findByRole("switch", { name: /Use Open Library/ });
    expect(sw).toBeDisabled();
    expect(screen.getAllByText("Set by the PROVIDERS_ENABLED environment variable")).toHaveLength(2);
  });

  it("renders provider terms as text when the URL has an unsupported scheme", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: withProviders((providers) => providers.map((p) => ({ ...p, terms_url: "data:text/plain,terms" }))) },
    });
    renderApp("/settings?tab=metadata");
    await screen.findByText(/TMDB\) terms/);
    expect(screen.queryByRole("link", { name: /TMDB\) terms/ })).not.toBeInTheDocument();
  });

  it("shows Ready, the missing-key message and a key field only for TMDB", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": {
        body: withProviders((ps) => ps.map((p) => (p.name === "tmdb" ? { ...p, enabled: true, reason: "missing_credentials" as const } : p))),
      },
    });
    renderApp("/settings?tab=metadata");
    const status = await screen.findByTestId("provider-tmdb-status");
    expect(status).toHaveTextContent("Needs an API key. Paste one below, or set TMDB_API_KEY in the server's environment.");
    expect(status.textContent).not.toContain("—");
    expect(screen.getByTestId("provider-openlibrary-status")).toHaveTextContent("Ready");
    expect(screen.getByText("This product uses the TMDB API but is not endorsed or certified by TMDB.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /TMDB\) terms/ })).toHaveAttribute("href", "https://www.themoviedb.org/api-terms-of-use");
    const field = screen.getByLabelText("TMDB API key");
    expect(field).toHaveAttribute("type", "password");
    expect(field).toHaveValue("");
    expect(screen.getByRole("link", { name: /Get a free key/ })).toHaveAttribute("href", "https://www.themoviedb.org/settings/api");
    expect(screen.getAllByLabelText(/API key/)).toHaveLength(1); // Open Library takes none
  });

  it("saves a pasted TMDB key with PUT and never shows it back", async () => {
    // TMDB already switched on, waiting for a key.
    const server = settingsServer(withProviders((ps) => ps.map((p) => (p.name === "tmdb" ? { ...p, enabled: true, source: "database" as const, reason: "missing_credentials" as const } : p))));
    const api = mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.type(await screen.findByLabelText("TMDB API key"), "0123456789abcdef0123456789abcdef");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(await screen.findByText("Key saved. TMDB uses it from the next lookup.")).toBeInTheDocument();
    const put = api.callsTo("PUT /api/v1/settings/providers/tmdb/credential")[0]!;
    expect(put.body).toEqual({ api_key: "0123456789abcdef0123456789abcdef" });
    expect(put.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(put.headers.get("Idempotency-Key")).toBeNull();
    expect(await screen.findByText("A key is saved in Settings.")).toBeInTheDocument();
    expect(screen.getByLabelText("Replace the TMDB API key")).toHaveValue("");
    expect(document.body.textContent).not.toContain("0123456789abcdef");
  });

  it("the first key switches TMDB on and says so", async () => {
    const server = settingsServer();
    mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    expect(await screen.findByTestId("provider-tmdb-status")).toHaveTextContent("Off");
    await user.type(screen.getByLabelText("TMDB API key"), "0123456789abcdef0123456789abcdef");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(await screen.findByText("Key saved and TMDB switched on.")).toBeInTheDocument();
    expect(await screen.findByRole("switch", { name: /Use The Movie Database/ })).toBeChecked();
    expect(screen.getByTestId("provider-tmdb-status")).toHaveTextContent("Ready");
  });

  it("a key TMDB refuses is not saved: the reason shows on the field, which keeps what was typed", async () => {
    const server = settingsServer();
    server.keyCheck = "rejected";
    mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    const field = await screen.findByLabelText("TMDB API key");
    await user.type(field, "0123456789abcdef0123456789abcdef");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(await screen.findByText(/TMDB refused this key/)).toBeInTheDocument();
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveValue("0123456789abcdef0123456789abcdef");
    expect(field).toHaveFocus();
    expect(screen.getByTestId("provider-tmdb-status")).toHaveTextContent("Off");
    expect(screen.queryByText(/Key saved/)).not.toBeInTheDocument();
  });

  it("a key that could not be checked is saved, and the page says it was not checked", async () => {
    const server = settingsServer();
    server.keyCheck = "unchecked";
    mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.type(await screen.findByLabelText("TMDB API key"), "0123456789abcdef0123456789abcdef");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    const notice = await screen.findByText(/Key saved and TMDB switched on/);
    expect(notice).toHaveTextContent("could not be checked, because TMDB did not answer");
  });

  it("removing the key switches TMDB off and says so", async () => {
    const server = settingsServer(
      withProviders((ps) => ps.map((p) => (p.name === "tmdb" ? { ...p, enabled: true, usable: true, reason: null, source: "database" as const, credentials_configured: true, credentials_source: "settings" as const } : p))),
    );
    mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Remove key" }));
    expect(await screen.findByText("Key removed and TMDB switched off.")).toBeInTheDocument();
    expect(await screen.findByRole("switch", { name: /Use The Movie Database/ })).not.toBeChecked();
  });

  it("removes a key saved in Settings", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/settings": {
        body: withProviders((ps) => ps.map((p) => (p.name === "tmdb" ? { ...p, credentials_configured: true, credentials_source: "settings" as const } : p))),
      },
      "DELETE /api/v1/settings/providers/tmdb/credential": { body: { ...settingsBody("https://catalog.example.lan", "database"), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.click(await screen.findByRole("button", { name: "Remove key" }));
    await screen.findByText("Key removed.");
    const del = api.callsTo("DELETE /api/v1/settings/providers/tmdb/credential")[0]!;
    expect(del.headers.get("X-CSRF-Token")).toBe("csrf-abc");
  });

  it("shows a key from TMDB_API_KEY as read-only, with no field", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": {
        body: withProviders((ps) => ps.map((p) => (p.name === "tmdb" ? { ...p, credentials_configured: true, credentials_source: "env" as const } : p))),
      },
    });
    renderApp("/settings?tab=metadata");
    expect(await screen.findByText("The key is set by TMDB_API_KEY in the server's environment, so it cannot be changed here.")).toBeInTheDocument();
    expect(screen.queryByLabelText(/TMDB API key/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove key" })).not.toBeInTheDocument();
  });

  it("shows the server's message for a key that does not look right", async () => {
    mockApi({
      ...loggedIn,
      "PUT /api/v1/settings/providers/tmdb/credential": apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
        errors: [{ loc: ["body", "api_key"], code: "invalid_api_key", message: "This does not look like a The Movie Database (TMDB) API key." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.type(await screen.findByLabelText("TMDB API key"), "nope");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(await screen.findByText(/does not look like/)).toBeInTheDocument();
    expect(screen.getByLabelText("TMDB API key")).toHaveAttribute("aria-invalid", "true");
  });

  it("checks for an empty key without a request", async () => {
    const api = mockApi({ ...loggedIn });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await screen.findByLabelText("TMDB API key");
    await user.click(screen.getByRole("button", { name: "Save key" }));
    expect(await screen.findByText("Paste the key first.")).toBeInTheDocument();
    expect(api.callsTo("PUT /api/v1/settings/providers/tmdb/credential")).toHaveLength(0);
  });

  it("names whatever variable the server reports, never a guess", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": {
        body: withProviders((ps) =>
          ps.map((p) => (p.name === "tmdb" ? { ...p, enabled: true, reason: "missing_credentials" as const, credentials_env: "OTHER_KEY" } : p)),
        ),
      },
    });
    renderApp("/settings?tab=metadata");
    expect(await screen.findByTestId("provider-tmdb-status")).toHaveTextContent("set OTHER_KEY in the server's environment");
  });

  it("shows Off for a disabled provider", async () => {
    mockApi({ ...loggedIn });
    renderApp("/settings?tab=metadata");
    expect(await screen.findByTestId("provider-tmdb-status")).toHaveTextContent("Off");
  });

  it("handles 422 setting_read_only with a message and refetches settings", async () => {
    const api = mockApi({
      ...loggedIn,
      "PATCH /api/v1/settings": apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
        errors: [{ loc: ["body", "providers", "tmdb", "enabled"], code: "setting_read_only", message: "PROVIDERS_ENABLED is set in the environment." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/settings?tab=metadata");
    await user.click(await screen.findByRole("switch", { name: /Use The Movie Database/ }));
    expect(await screen.findByText("Set by the PROVIDERS_ENABLED environment variable, so it cannot be changed here.")).toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/settings").length).toBeGreaterThan(1);
  });
});

describe("other addresses", () => {
  const withHosts = (value: string[], envValue: string[] = []) => {
    const b = settingsBody("https://catalog.example.lan", "database");
    return { ...b, allowed_hosts: { ...b.allowed_hosts, value, env_value: envValue, source: value.length ? ("database" as const) : ("default" as const) } };
  };

  it("explains that private addresses always work and shows an empty list", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/settings": { body: withHosts([]) } });
    renderApp("/settings");
    expect(await screen.findByRole("heading", { name: "Other addresses" })).toBeInTheDocument();
    expect(screen.getByText(/192\.168\.1\.20/)).toBeInTheDocument();
    expect(screen.getByText("No other addresses yet.")).toBeInTheDocument();
    expect(screen.getByLabelText("Add an address")).toBeInTheDocument();
  });

  it("adds an address by sending the whole list with CSRF and an idempotency key", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: withHosts(["books.lan"]) },
      "PATCH /api/v1/settings": { body: { ...withHosts(["books.lan", "nas.local"]), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings");
    await user.type(await screen.findByLabelText("Add an address"), "https://nas.local:8090/library");
    await user.click(screen.getByRole("button", { name: "Add address" }));
    expect(await screen.findByText("nas.local added. It works from the next page load.")).toBeInTheDocument();
    const patch = api.callsTo("PATCH /api/v1/settings")[0]!;
    expect(patch.body).toEqual({ allowed_hosts: ["books.lan", "nas.local"], confirm_origin_change: false });
    expect(patch.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(patch.headers.get("Idempotency-Key")).toBeTruthy();
    expect(screen.getByLabelText("Add an address")).toHaveValue("");
  });

  it("removes an address", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: withHosts(["books.lan", "nas.local"]) },
      "PATCH /api/v1/settings": { body: { ...withHosts(["nas.local"]), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/settings");
    const list = await screen.findByRole("list", { name: "Other addresses" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    await user.click(within(list).getByRole("button", { name: "Remove books.lan" }));
    expect(await screen.findByText("books.lan removed.")).toBeInTheDocument();
    expect(api.callsTo("PATCH /api/v1/settings")[0]!.body).toEqual({ allowed_hosts: ["nas.local"], confirm_origin_change: false });
  });

  it("shows ALLOWED_HOSTS entries read-only, without a remove button", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/settings": { body: withHosts(["books.lan"], ["proxy.lan"]) } });
    renderApp("/settings");
    const list = await screen.findByRole("list", { name: "Other addresses" });
    expect(within(list).getByText("proxy.lan")).toBeInTheDocument();
    expect(within(list).getByText("Set by the ALLOWED_HOSTS environment variable (read-only)")).toBeInTheDocument();
    expect(within(list).queryByRole("button", { name: "Remove proxy.lan" })).not.toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Remove books.lan" })).toBeInTheDocument();
  });

  it("shows the server's message on the field for an invalid address", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: withHosts([]) },
      "PATCH /api/v1/settings": apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
        errors: [{ loc: ["body", "allowed_hosts", 0], code: "invalid_host", message: "Wildcards are not supported; list each name." }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/settings");
    const field = await screen.findByLabelText("Add an address");
    await user.type(field, "*.lan");
    await user.click(screen.getByRole("button", { name: "Add address" }));
    expect(await screen.findByText("Wildcards are not supported; list each name.")).toBeInTheDocument();
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveValue("*.lan");
  });

  it("checks empty and duplicate entries without a request", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/settings": { body: withHosts(["books.lan"], ["proxy.lan"]) } });
    const user = userEvent.setup();
    renderApp("/settings");
    await user.click(await screen.findByRole("button", { name: "Add address" }));
    expect(await screen.findByText("Enter an address.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Add an address"), "Proxy.LAN");
    await user.click(screen.getByRole("button", { name: "Add address" }));
    expect(await screen.findByText("This address is already in the list.")).toBeInTheDocument();
    expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(0);
  });

  it("asks before removing the address this page is using, and says what will happen", async () => {
    // jsdom serves this page at https://catalog.example.lan/; the base URL is another name, so this entry is what lets the page in.
    const hosts = withHosts([window.location.hostname, "nas.local"]);
    const server = settingsServer({ ...hosts, base_url: { ...hosts.base_url, value: "https://books.example.net" } });
    const api = mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings");
    const list = await screen.findByRole("list", { name: "Other addresses" });
    await user.click(within(list).getByRole("button", { name: `Remove ${window.location.hostname}` }));
    const warning = await screen.findByTestId("remove-current-host");
    expect(warning).toHaveTextContent(`You are using ${window.location.hostname} right now`);
    expect(warning).toHaveTextContent(/stops working at this address/);
    expect(warning).toHaveTextContent("https://books.example.net");
    expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(0);
    await user.click(within(warning).getByRole("button", { name: "Keep it" }));
    expect(screen.queryByTestId("remove-current-host")).not.toBeInTheDocument();
    expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(0);

    await user.click(within(list).getByRole("button", { name: `Remove ${window.location.hostname}` }));
    await user.click(within(await screen.findByTestId("remove-current-host")).getByRole("button", { name: "Remove it anyway" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(1));
    expect(server.state.allowed_hosts.value).toEqual(["nas.local"]);
  });

  it("removes the address in use without asking when ALLOWED_HOSTS also names it", async () => {
    const here = window.location.hostname;
    const hosts = withHosts([here], [here]);
    const server = settingsServer({ ...hosts, base_url: { ...hosts.base_url, value: "https://books.example.net" } });
    const api = mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings");
    await user.click(await screen.findByRole("button", { name: `Remove ${here}` }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(1));
    expect(screen.queryByTestId("remove-current-host")).not.toBeInTheDocument();
  });

  it("removes another address without asking", async () => {
    const server = settingsServer(withHosts(["books.lan", "nas.local"]));
    const api = mockApi({ ...loggedIn, ...server.routes });
    const user = userEvent.setup();
    renderApp("/settings");
    await user.click(await screen.findByRole("button", { name: "Remove books.lan" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/settings")).toHaveLength(1));
    expect(screen.queryByTestId("remove-current-host")).not.toBeInTheDocument();
  });

  it("the add field's example reads as an example, not as a filled-in value", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/settings": { body: withHosts([]) } });
    renderApp("/settings");
    const field = await screen.findByLabelText("Add an address");
    expect(field).not.toHaveAttribute("placeholder", "nas.local");
    expect(field).toHaveValue("");
  });
});

describe("400 HOST_NOT_ALLOWED", () => {
  const blocked = apiError(400, "HOST_NOT_ALLOWED", "This host is not allowed.", { host: "catalog.example.lan" });

  it("Settings explains the address is no longer allowed instead of 'Could not load settings.'", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/settings": blocked });
    renderApp("/settings");
    const alert = await screen.findByTestId("host-not-allowed");
    expect(alert).toHaveTextContent(`Slipcase no longer answers at ${window.location.hostname}`);
    expect(alert).toHaveTextContent(/local network address made of numbers, such as 192\.168\.1\.20/);
    expect(alert).toHaveTextContent("Settings → Other addresses");
    // From the host, too (the server's own hint names it): slipcase-admin hosts add, by fix-sec.
    expect(alert).toHaveTextContent("slipcase-admin hosts add");
    expect(screen.queryByText("Could not load settings.")).not.toBeInTheDocument();
  });

  it("any page shows the same message when a request is refused for the address", async () => {
    mockApi({ ...loggedIn, "GET /api/v1/search": blocked });
    renderApp("/library");
    expect(await screen.findByTestId("host-not-allowed")).toHaveTextContent(`Slipcase no longer answers at ${window.location.hostname}`);
  });
});

describe("session expiry", () => {
  it("sends the user to login with a notice when an API call returns 401", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/search": apiError(401, "UNAUTHENTICATED", "expired", { reason: "session_expired" }),
    });
    renderApp("/library");
    expect(await screen.findByText(/session expired/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });
});
