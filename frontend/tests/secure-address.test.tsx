import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { secureAddress } from "@/lib/api/connection";
import { apiError, loggedIn, meBody, mockApi, renderApp, type MockReply } from "./helpers";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

const autoHttps = { "GET /api/v1/connection": { body: { auto_https: true, https_port: 18443 } } };

describe("ADR-0014: the secure address", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("builds https://<same host>:<port><same path, query and fragment>", () => {
    expect(secureAddress("http://192.168.1.20:8080/scan?x=1#top", 8443)).toBe("https://192.168.1.20:8443/scan?x=1#top");
    expect(secureAddress("http://[fd00::5]:8080/help/https", 8443)).toBe("https://[fd00::5]:8443/help/https");
    expect(secureAddress("http://nas.lan:8080/scan", 443)).toBe("https://nas.lan/scan");
  });

  it("plain HTTP with automatic HTTPS: the scan notice offers the switch and says what the browser will show", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const api = mockApi({ ...loggedIn, ...autoHttps });
    renderApp("/scan?hint=BOOK");

    const link = await screen.findByRole("link", { name: "Switch to the secure address" });
    const expected = `https://${window.location.hostname}:18443/scan?hint=BOOK`;
    expect(link).toHaveAttribute("href", expected);
    const offer = screen.getByTestId("secure-address");
    // What the browser will actually say, why that is expected here, and the exact taps.
    expect(offer).toHaveTextContent(/expected/);
    expect(offer).toHaveTextContent(/certificate was made by your own Accession server for this address/);
    const chrome = within(offer).getByText(/Chrome/);
    expect(chrome).toHaveTextContent("“Your connection is not private”");
    expect(chrome).toHaveTextContent("Advanced");
    expect(chrome).toHaveTextContent(`Proceed to ${window.location.hostname} (unsafe)`);
    const safari = within(offer).getByText(/Safari/);
    expect(safari).toHaveTextContent("“This Connection Is Not Private”");
    expect(safari).toHaveTextContent("Show Details");
    expect(safari).toHaveTextContent("visit this website");
    expect(safari).toHaveTextContent(/then Visit Website to confirm/);
    expect(screen.getByText(/switch to this server's secure address below/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "HTTPS setup guide" })).toHaveAttribute("href", "/help/https");
    expect(api.callsTo("GET /api/v1/connection")).toHaveLength(1);
  });

  const setupDone = {
    user: meBody.user,
    csrf_token: "csrf-abc",
    notice: null,
    book_lookups: { requested: true, enabled: true, read_only: false, offline: false },
    warnings: [],
    session: { idle_expires_at: "2026-12-07T00:00:00Z", absolute_expires_at: "2027-02-05T00:00:00Z" },
  };
  const finishSetup = async () => {
    const user = userEvent.setup();
    renderApp("/setup");
    await user.type(await screen.findByLabelText("Setup code"), "7KQ2-M9XA-4VTD");
    await user.type(screen.getByLabelText("Display name"), "Ada");
    await user.type(screen.getByLabelText("Username"), "ada");
    await user.type(screen.getByLabelText("Password"), "correct horse battery staple");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByRole("heading", { name: "You are set up" });
  };
  const setupApi = (extra: Record<string, MockReply> = {}) => {
    let done = false;
    return mockApi({
      "GET /api/v1/setup": () => ({ body: { setup_required: !done } }),
      "GET /api/v1/auth/me": () => (done ? { body: meBody } : apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" })),
      "POST /api/v1/setup": () => {
        done = true;
        return { status: 201, body: setupDone };
      },
      ...extra,
    });
  };

  it("setup done on plain HTTP with automatic HTTPS: offers the secure address (to Scan) above 'Add your first item'", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    setupApi(autoHttps);
    await finishSetup();
    const lead = await screen.findByText("To scan with your phone's camera, switch to the secure address.");
    const link = screen.getByRole("link", { name: "Switch to the secure address" });
    expect(link).toHaveAttribute("href", `https://${window.location.hostname}:18443/scan`);
    const first = screen.getByRole("link", { name: "Add your first item" });
    expect(lead.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(link.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("setup done on a secure page: no secure-address offer, no connection request", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(true);
    const api = setupApi(autoHttps);
    await finishSetup();
    expect(screen.queryByText(/switch to the secure address/)).not.toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/connection")).toHaveLength(0);
  });

  it("the HTTPS guide leads with ./accession https on for Tailscale and keeps the manual form as 'by hand'", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(true);
    mockApi({ ...loggedIn });
    renderApp("/help/https");
    const item = (await screen.findByText("Tailscale")).closest("li")!;
    const text = item.textContent!;
    expect(text).toContain("./accession https on");
    expect(text).toMatch(/By hand/);
    expect(text.indexOf("./accession https on")).toBeLessThan(text.indexOf("BASE_URL"));
    // The helper registers the *.ts.net name itself (accession-admin hosts add): nothing to add by hand.
    expect(text).toMatch(/adds that name to Settings → Other addresses for you/);
  });

  it("the scan notice keeps the HTTPS guide link out of the running text (on a phone a tall inline link spreads the lines)", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    mockApi({ ...loggedIn, ...autoHttps });
    renderApp("/scan");
    const guide = await screen.findByRole("link", { name: "HTTPS setup guide" });
    const sentence = screen.getByText(/Live scanning needs a secure \(HTTPS\) connection/);
    expect(sentence.contains(guide)).toBe(false);
  });

  it("plain HTTP without automatic HTTPS: no switch, the setup guidance stays", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const api = mockApi({ ...loggedIn });
    renderApp("/scan");
    expect(await screen.findByText(/To enable the live camera, set up HTTPS/)).toBeInTheDocument();
    await waitFor(() => expect(api.callsTo("GET /api/v1/connection")).toHaveLength(1));
    expect(screen.queryByRole("link", { name: "Switch to the secure address" })).not.toBeInTheDocument();
  });

  it("an already secure page never offers it and never asks", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(true);
    Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: vi.fn(async () => new Promise(() => {})) }, configurable: true });
    const api = mockApi({ ...loggedIn, ...autoHttps });
    renderApp("/help/https");
    expect(await screen.findByRole("heading", { name: /Set up HTTPS/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Switch to the secure address" })).not.toBeInTheDocument();
    expect(api.callsTo("GET /api/v1/connection")).toHaveLength(0);
  });

  it("the HTTPS guide offers the switch on a plain-HTTP page", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    mockApi({ ...loggedIn, ...autoHttps });
    const user = userEvent.setup();
    renderApp("/help/https");
    expect(await screen.findByRole("heading", { name: "Use this server's secure address" })).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Switch to the secure address" });
    expect(link).toHaveAttribute("href", `https://${window.location.hostname}:18443/help/https`);
    expect(screen.getByText(/You stay signed in when you switch/)).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Back to Scan" }));
    expect(await screen.findByRole("link", { name: "Switch to the secure address" })).toHaveAttribute(
      "href",
      `https://${window.location.hostname}:18443/scan`,
    );
  });
});
