import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { adminUser, loggedIn, meBody, mockApi, renderApp } from "./helpers";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

const resolved = {
  input: { raw: "9780000000026", symbology: null, addon: null, media_hint: null },
  classification: {},
  normalized_identifiers: [],
  match_status: "KNOWN_RELEASE",
  matches: [],
  candidates: [],
  needs_review: false,
  warnings: [],
};

describe("Scan page", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("insecure context: explains, never calls getUserMedia, typed entry resolves via the API", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const gum = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: gum }, configurable: true });
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": { body: resolved } });
    renderApp("/scan");

    expect(await screen.findByText(/needs a secure \(HTTPS\) connection/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "HTTPS setup guide" })).toHaveAttribute("href", "/help/https");
    expect(screen.getByRole("button", { name: /Take or upload barcode photo/ })).toBeInTheDocument();
    expect(screen.queryByTestId("viewfinder")).not.toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("Looking for"), "BOOK");
    await userEvent.type(screen.getByLabelText("Enter code"), "978-0-00-000002-6");
    await userEvent.click(screen.getByRole("button", { name: "Look up" }));

    const result = await screen.findByRole("dialog", { name: "Scan result" });
    expect(within(result).getByTestId("state-known")).toHaveTextContent("Matching release");
    await userEvent.click(within(result).getByRole("button", { name: "Skip" }));
    expect(result).not.toBeInTheDocument();
    expect(screen.getByTestId("toast")).toHaveTextContent("Skipped");
    expect(screen.getByTestId("added-count")).toHaveTextContent("0");
    expect(api.callsTo("POST /api/v1/intake/resolve")).toHaveLength(1);
    expect(api.callsTo("POST /api/v1/intake/resolve")[0]!.body).toEqual({
      raw_code: "9780000000026",
      symbology: null,
      addon: null,
      media_hint: "BOOK",
    });
    expect(gum).not.toHaveBeenCalled();
  });

  it("shows permission-denied copy with fallbacks when the camera is refused", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(true);
    const denied = Object.assign(new Error("denied"), { name: "NotAllowedError" });
    Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: vi.fn(async () => Promise.reject(denied)) }, configurable: true });
    mockApi({ ...loggedIn });
    renderApp("/scan");
    expect(await screen.findByText(/Camera access was denied/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Take or upload barcode photo/ })).toBeInTheDocument();
    expect(screen.getByLabelText("Enter code")).toBeInTheDocument();
  });

  it("is hidden from viewers", async () => {
    const viewerMe = { ...meBody, user: { ...adminUser, role: "viewer" }, effective_scopes: ["catalog:read"] };
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: viewerMe }, "GET /api/v1/search": { body: { items: [], total: 0, limit: 25, offset: 0 } } });
    renderApp("/scan");
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Scan" })).not.toBeInTheDocument());
    expect(screen.queryByRole("link", { name: /Scan/ })).not.toBeInTheDocument();
  });
});
