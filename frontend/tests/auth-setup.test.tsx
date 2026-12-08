import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { App } from "@/app/App";
import { setCsrfToken } from "@/lib/api/client";
import { apiError, loggedIn, mockApi, meBody, openMore, renderApp } from "./helpers";

const lookupsOn = { requested: true, enabled: true, read_only: false, offline: false };

const session = {
  user: meBody.user,
  csrf_token: "csrf-abc",
  notice: null,
  book_lookups: lookupsOn,
  warnings: [],
  session: { idle_expires_at: "2026-12-07T00:00:00Z", absolute_expires_at: "2027-02-05T00:00:00Z" },
};

const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

async function openAdvanced(user: ReturnType<typeof userEvent.setup>) {
  const summary = await screen.findByText("Advanced");
  if (!summary.closest("details")?.open) await user.click(summary);
}

async function fillSetup(user: ReturnType<typeof userEvent.setup>, baseUrl?: string, code: string | null = "7KQ2-M9XA-4VTD") {
  if (code !== null) await user.type(await screen.findByLabelText("Setup code"), code);
  await user.type(await screen.findByLabelText("Display name"), "Ada");
  await user.type(screen.getByLabelText("Username"), "ada");
  await user.type(screen.getByLabelText("Password"), "correct horse battery staple");
  if (baseUrl) {
    await openAdvanced(user);
    const field = screen.getByLabelText(/Base URL/);
    await user.clear(field);
    await user.type(field, baseUrl);
  }
}

function setupRoutes(reply: () => { status?: number; body?: unknown } = () => ({ status: 201, body: session })) {
  let loggedInNow = false;
  return mockApi({
    "GET /api/v1/setup": { body: { setup_required: true } },
    "GET /api/v1/auth/me": () => (loggedInNow ? { body: meBody } : apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" })),
    "POST /api/v1/setup": () => {
      const r = reply();
      if ((r.status ?? 200) < 300) loggedInNow = true;
      return r;
    },
  });
}

/** Render at `route` with a probe that shows the router's current location (path + hash). */
function renderWithLocation(route: string) {
  setCsrfToken(null);
  function Probe() {
    const loc = useLocation();
    return <output data-testid="location">{loc.pathname + loc.search + loc.hash}</output>;
  }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <App />
        <Probe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("first-run setup", () => {
  it("redirects to the wizard, shows a setup-code error, then succeeds", async () => {
    let attempts = 0;
    const api = setupRoutes(() => {
      attempts += 1;
      if (attempts === 1) return apiError(401, "UNAUTHENTICATED", "The setup code is not valid.", { reason: "invalid_setup_code" });
      return { status: 201, body: session };
    });
    const user = userEvent.setup();
    renderApp("/library");

    await fillSetup(user);
    await openAdvanced(user);
    expect((screen.getByLabelText(/Base URL/) as HTMLInputElement).value).toBe("https://catalog.example.lan");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/setup code is not right/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/signed in as the administrator/)).toBeInTheDocument();

    const posts = api.callsTo("POST /api/v1/setup");
    expect(posts[1]?.body).toMatchObject({ setup_code: "7KQ2-M9XA-4VTD", username: "ada", base_url: "https://catalog.example.lan", confirm_origin_change: false });
    expect(posts[1]?.headers.get("Idempotency-Key")).toBeNull();
  });

  it("recovers a session outage after setup without creating the account again", async () => {
    const api = setupRoutes();
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    api.set("GET /api/v1/auth/me", apiError(500, "UNAVAILABLE", "Unavailable"));
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByText(/Could not reach the server/);
    api.set("GET /api/v1/auth/me", { body: meBody });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByRole("heading", { name: "You are set up" });
    expect(api.callsTo("POST /api/v1/setup")).toHaveLength(1);
  });

  it("asks for confirmation on base_url_origin_mismatch and resubmits with confirm_origin_change", async () => {
    let first = true;
    const api = setupRoutes(() => {
      if (first) {
        first = false;
        return apiError(422, "VALIDATION_FAILED", "mismatch", {
          reason: "base_url_origin_mismatch",
          errors: [{ loc: ["body", "base_url"], code: "base_url_origin_mismatch", message: "mismatch" }],
        });
      }
      return { status: 201, body: session };
    });
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user, "https://other.example.org");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    expect(await screen.findByText(/does not match this page/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use it anyway" }));
    expect(await screen.findByText(/signed in as the administrator/)).toBeInTheDocument();

    const posts = api.callsTo("POST /api/v1/setup");
    expect(posts).toHaveLength(2);
    expect(posts[0]?.body).toMatchObject({ base_url: "https://other.example.org", confirm_origin_change: false });
    expect(posts[1]?.body).toMatchObject({ base_url: "https://other.example.org", confirm_origin_change: true });
  });

  it("keeps the base URL and time zone behind Advanced, closed by default", async () => {
    setupRoutes();
    renderApp("/setup");
    const summary = await screen.findByText("Advanced");
    expect(summary.closest("details")?.open).toBe(false);
    expect(screen.getByLabelText("Display name")).toBeVisible();
    expect(screen.getByLabelText("Username")).toBeVisible();
    expect(screen.getByLabelText("Password")).toBeVisible();
    expect(screen.getByLabelText("Setup code")).toBeVisible();
  });

  it("tells a person without the link where to find the setup code", async () => {
    setupRoutes();
    renderApp("/setup");
    const field = await screen.findByLabelText("Setup code");
    const hint = document.getElementById(field.getAttribute("aria-describedby")!.split(" ").at(-1)!)!;
    expect(hint).toHaveTextContent(/installer printed it/i);
    expect(hint).toHaveTextContent("./slipcase setup-link");
    expect(hint).toHaveTextContent(/SETUP CODE in the container log/);
  });

  it("fills the code in from the #code= link, normalises it and removes it from the address", async () => {
    const api = setupRoutes();
    const user = userEvent.setup();
    renderWithLocation("/setup#code=7kq2%20m9xa-4vtd");
    const field = (await screen.findByLabelText("Setup code")) as HTMLInputElement;
    expect(field.value).toBe("7KQ2-M9XA-4VTD");
    expect(screen.getByText(/Filled in from your setup link/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(/^\/setup$/));
    // The code stays filled in after the fragment is gone.
    expect(field.value).toBe("7KQ2-M9XA-4VTD");

    await fillSetup(user, undefined, null);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/signed in as the administrator/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/setup")[0]?.body).toMatchObject({ setup_code: "7KQ2-M9XA-4VTD" });
  });

  it("keeps the link's code when the app redirects to setup", async () => {
    setupRoutes();
    renderWithLocation("/library#code=7KQ2-M9XA-4VTD");
    expect(((await screen.findByLabelText("Setup code")) as HTMLInputElement).value).toBe("7KQ2-M9XA-4VTD");
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(/^\/setup$/));
  });

  it("a truncated or garbled link code is shown as it came, to check and fix, not dropped", async () => {
    setupRoutes();
    renderWithLocation("/library#code=7KQ2-M9XA");
    const field = (await screen.findByLabelText("Setup code")) as HTMLInputElement;
    expect(field.value).toBe("7KQ2-M9XA");
    expect(screen.queryByText(/Filled in from your setup link/)).not.toBeInTheDocument();
    expect(field).toHaveAccessibleDescription(/The code from your setup link looks incomplete/);
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(/^\/setup$/));
  });

  it("ignores a fragment with no code in it", async () => {
    setupRoutes();
    renderApp("/setup#top");
    expect(((await screen.findByLabelText("Setup code")) as HTMLInputElement).value).toBe("");
  });

  it("a wrong code: focus goes to the code field, whose error is its description; everything typed stays", async () => {
    setupRoutes(() => apiError(401, "UNAUTHENTICATED", "The setup code is not valid.", { reason: "invalid_setup_code" }));
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    const code = screen.getByLabelText("Setup code");
    await waitFor(() => expect(code).toHaveFocus());
    expect(code).toHaveAttribute("aria-invalid", "true");
    expect(code).toHaveAccessibleDescription(/That setup code is not right/);
    expect(code).toHaveValue("7KQ2-M9XA-4VTD");
    expect(screen.getByLabelText("Display name")).toHaveValue("Ada");
    expect(screen.getByLabelText("Password")).toHaveValue("correct horse battery staple");
  });

  it("a weak password: focus goes to the password field, its error announced as its description", async () => {
    setupRoutes(() =>
      apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
        errors: [{ loc: ["body", "password"], code: "password_too_weak", message: "This password is too common. Use a longer passphrase." }],
      }),
    );
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    const password = screen.getByLabelText("Password");
    await waitFor(() => expect(password).toHaveFocus());
    expect(password).toHaveAccessibleDescription(/too common/);
    expect(password).toHaveValue("correct horse battery staple");
    expect(document.activeElement).not.toBe(document.body);
  });

  it("an error with no field (too many attempts) moves focus to the alert", async () => {
    setupRoutes(() => apiError(429, "RATE_LIMITED", "Too many.", {}));
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Too many attempts");
    await waitFor(() => expect(alert).toHaveFocus());
  });

  it("the base URL hint matches the pre-filled value", async () => {
    setupRoutes();
    const user = userEvent.setup();
    renderApp("/setup");
    await openAdvanced(user);
    const base = screen.getByLabelText(/Base URL/);
    expect(base).toHaveValue("https://catalog.example.lan");
    const hint = base.getAttribute("aria-describedby")!.split(" ").map((id) => document.getElementById(id)!.textContent).join(" ");
    expect(hint).toMatch(/filled in from the address of this page/);
    expect(hint).not.toMatch(/Leave empty/);
    await user.clear(base);
    expect(base.getAttribute("aria-describedby")!.split(" ").map((id) => document.getElementById(id)!.textContent).join(" ")).toMatch(/Leave empty/);
  });

  it("the base URL confirmation says how to fix a wrong address without an unexplained command", async () => {
    setupRoutes(() =>
      apiError(422, "VALIDATION_FAILED", "mismatch", {
        reason: "base_url_origin_mismatch",
        errors: [{ loc: ["body", "base_url"], code: "base_url_origin_mismatch", message: "mismatch" }],
      }),
    );
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user, "https://other.example.org");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    const warning = (await screen.findByText(/does not match this page/i)).closest("[role=status]")!;
    expect(warning).toHaveTextContent("Settings → Address");
    expect(warning).toHaveTextContent("docker compose exec slipcase slipcase-admin set-base-url");
    expect(warning).toHaveTextContent(/in the install folder/);
  });

  it("the done screen drops the welcome header and says 'You are set up' once", async () => {
    setupRoutes();
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByRole("heading", { name: "You are set up" });
    expect(screen.queryByRole("heading", { name: "Welcome to Slipcase" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Create the first account/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/You are set up/)).toHaveLength(1);
  });

  it("with no base URL stored, the done screen says which addresses work now (the claim ends the any-address exemption)", async () => {
    // security.md §5: once the first account exists, a name not allowed gets HOST_NOT_ALLOWED, base URL or not.
    const api = setupRoutes();
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByText("Advanced"));
    await user.clear(screen.getByLabelText(/Base URL/));
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByRole("heading", { name: "You are set up" });
    expect(api.callsTo("POST /api/v1/setup")[0]!.body).toMatchObject({ base_url: null });
    const note = screen.getByTestId("done-base-url");
    expect(note).toHaveTextContent(/local network addresses made of numbers, such as 192\.168\.1\.20/);
    expect(note).toHaveTextContent("Settings → Other addresses");
    expect(note).not.toHaveTextContent(/any address/i);
  });

  it("goes to sign in when setup is already complete, link or not", async () => {
    mockApi({
      "GET /api/v1/setup": { body: { setup_required: false } },
      "GET /api/v1/auth/me": apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" }),
    });
    renderWithLocation("/setup#code=7KQ2-M9XA-4VTD");
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(/^\/login$/));
  });

  it("sends the browser time zone and book lookups on by default", async () => {
    const api = setupRoutes();
    const user = userEvent.setup();
    renderApp("/setup");
    const lookups = await screen.findByRole("checkbox", { name: "Look up book details online (Open Library)" });
    expect(lookups).toBeChecked();
    const hint = document.getElementById(lookups.getAttribute("aria-describedby")!)!;
    expect(hint).toHaveTextContent(/barcode or ISBN number and the search text go to openlibrary.org/);
    expect(hint).toHaveTextContent(/Nothing about you or your library/);
    expect(hint).toHaveTextContent(/any time in Settings/);
    await openAdvanced(user);
    expect((screen.getByLabelText("Time zone") as HTMLInputElement).value).toBe(browserZone);

    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/signed in as the administrator/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/setup")[0]?.body).toMatchObject({ timezone: browserZone, enable_book_lookups: true });

    expect(screen.getByText(/Book lookups are on/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add your first item" })).toHaveAttribute("href", "/scan");
    expect(screen.getByRole("link", { name: "Go to the library" })).toHaveAttribute("href", "/library");
    expect(screen.queryByRole("button", { name: /Review the base URL/ })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /address settings/i })).toHaveAttribute("href", "/settings");
  });

  it("sends an edited time zone and shows its error inside Advanced", async () => {
    let first = true;
    const api = setupRoutes(() => {
      if (first) {
        first = false;
        return apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
          errors: [{ loc: ["body", "timezone"], code: "invalid_timezone", message: "Unknown time zone. Choose a name such as Europe/Berlin." }],
        });
      }
      return { status: 201, body: session };
    });
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await openAdvanced(user);
    const tz = screen.getByLabelText("Time zone");
    await user.clear(tz);
    await user.type(tz, "Mars/Base");
    await user.click(screen.getByText("Advanced")); // close it again
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/Unknown time zone/)).toBeVisible();
    expect(screen.getByText("Advanced").closest("details")?.open).toBe(true);
    await waitFor(() => expect(tz).toHaveFocus());
    await user.clear(tz);
    await user.type(tz, "Europe/Berlin");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/signed in as the administrator/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/setup")[1]?.body).toMatchObject({ timezone: "Europe/Berlin" });
  });

  it("unticked lookups: sends false and the done screen says how to turn them on", async () => {
    const api = setupRoutes(() => ({ status: 201, body: { ...session, book_lookups: { requested: false, enabled: false, read_only: false, offline: false } } }));
    const user = userEvent.setup();
    renderApp("/setup");
    await user.click(await screen.findByRole("checkbox", { name: /Look up book details/ }));
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/Book lookups are off/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings, Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
    expect(api.callsTo("POST /api/v1/setup")[0]?.body).toMatchObject({ enable_book_lookups: false });
  });

  it("says so when PROVIDERS_ENABLED decided instead of the checkbox", async () => {
    setupRoutes(() => ({ status: 201, body: { ...session, book_lookups: { requested: true, enabled: false, read_only: true, offline: false } } }));
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/PROVIDERS_ENABLED/)).toBeInTheDocument();
    expect(screen.queryByText(/Book lookups are on/)).not.toBeInTheDocument();
  });

  it("says so when PROVIDERS_OFFLINE keeps lookups from leaving the server", async () => {
    setupRoutes(() => ({ status: 201, body: { ...session, book_lookups: { requested: true, enabled: true, read_only: false, offline: true } } }));
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/PROVIDERS_OFFLINE/)).toBeInTheDocument();
    expect(screen.queryByText(/Book lookups are on/)).not.toBeInTheDocument();
  });

  it("moves focus to the confirmation when setup is done", async () => {
    setupRoutes();
    const user = userEvent.setup();
    renderApp("/setup");
    await fillSetup(user);
    await user.click(screen.getByRole("button", { name: "Create account" }));
    const heading = await screen.findByRole("heading", { name: "You are set up" });
    await waitFor(() => expect(heading).toHaveFocus());
  });
});

describe("login", () => {
  it("logs in, attaches the CSRF token on later unsafe requests, and shows the base-URL notice once", async () => {
    let authed = false;
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": () => (authed ? { body: meBody } : apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" })),
      "POST /api/v1/auth/login": () => {
        authed = true;
        return { body: { ...session, notice: { code: "BASE_URL_DERIVED", base_url: "https://catalog.example.lan" } } };
      },
      "GET /api/v1/works": { body: { items: [], total: 0, limit: 50, offset: 0 } },
      "POST /api/v1/auth/logout": { status: 204 },
    });
    const user = userEvent.setup();
    renderApp("/add");

    // 401 on /auth/me sends us to login with the return path.
    await user.type(await screen.findByLabelText("Username"), "ada");
    await user.type(screen.getByLabelText("Password"), "pw-correct-horse");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Add a title" })).toBeInTheDocument();
    expect(screen.getByText(/Base URL set to/)).toBeInTheDocument();
    const login = api.callsTo("POST /api/v1/auth/login")[0]!;
    expect(login.body).toEqual({ username: "ada", password: "pw-correct-horse" });
    expect(login.headers.get("X-CSRF-Token")).toBeNull();

    // Logout is an unsafe request: it must carry the token.
    await openMore(user);
    await user.click(screen.getByRole("button", { name: /Sign out/ }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/auth/logout")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/auth/logout")[0]?.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    // And the app really is signed out: the login form, not the previous user's pages.
    expect(await screen.findByLabelText("Username")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Sign out/ })).not.toBeInTheDocument();
  });

  it("signs out from Account and returns to the branded login card", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/auth/logout": { status: 204 } });
    const user = userEvent.setup();
    renderApp("/account");
    expect(await screen.findByRole("heading", { name: "Ada" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Display preferences" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: /^Sign out$/ }));
    expect(await screen.findByRole("heading", { name: /^Slipcase$/ })).toBeVisible();
    expect(screen.getByText("Every copy, accounted for.")).toBeVisible();
    expect(api.callsTo("POST /api/v1/auth/logout")[0]?.headers.get("X-CSRF-Token")).toBe("csrf-abc");
  });

  it("shows an error on bad credentials", async () => {
    mockApi({
      "GET /api/v1/setup": { body: { setup_required: false } },
      "GET /api/v1/auth/me": apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" }),
      "POST /api/v1/auth/login": apiError(401, "UNAUTHENTICATED", "bad", { reason: "invalid_credentials" }),
    });
    const user = userEvent.setup();
    renderApp("/login");
    await user.type(await screen.findByLabelText("Username"), "ada");
    await user.type(screen.getByLabelText("Password"), "nope");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText(/not correct/)).toBeInTheDocument();
  });
});
