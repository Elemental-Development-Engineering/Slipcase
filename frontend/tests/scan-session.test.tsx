import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "@/lib/api/client";
import { recordItem, resetSessionForTests } from "@/features/scan/session";
import { adminUser, loggedIn, meBody, mockApi, openMore, renderApp } from "./helpers";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

const retryBody = { raw_code: "9780000000026", work: { mode: "new", title: "Pending" } } as never;

function scanKeys(): string[] {
  return Object.keys(sessionStorage).filter((k) => k.startsWith("slipcase.scan.session"));
}

beforeEach(() => {
  vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
  resetSessionForTests();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("R1-05: the scan session belongs to one signed-in user", () => {
  it("is stored under the user id, and sign-out clears the retry bodies and keys", async () => {
    mockApi({ ...loggedIn, "POST /api/v1/auth/logout": { status: 204 } });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    act(() => void recordItem({ code: "9780000000026", title: null, outcome: "pending", retry: { body: retryBody, key: "k-1" } }));
    expect(scanKeys()).toEqual([expect.stringContaining("u1")]);
    expect(screen.queryByTestId("recent-list")).not.toBeInTheDocument();
    const trigger = screen.getByRole("button", { name: "Recent (1)" });
    await user.click(trigger);
    const recent = within(screen.getByRole("dialog", { name: "Recent scans" }));
    expect(recent.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(recent.getByRole("checkbox", { name: "Beep" })).not.toBeChecked();
    await user.keyboard("{Escape}");
    expect(trigger).toHaveFocus();

    await openMore(user);
    await user.click(screen.getByRole("button", { name: /Sign out/ }));
    await waitFor(() => expect(scanKeys()).toEqual([]));
    expect(JSON.stringify(Object.entries(sessionStorage))).not.toContain("k-1");
  });

  it("a different user in the same tab starts with an empty list", async () => {
    mockApi({ ...loggedIn, "POST /api/v1/auth/logout": { status: 204 } });
    const first = renderApp("/scan");
    await screen.findByLabelText("Enter code");
    act(() => void recordItem({ code: "9780000000026", title: "Mine", outcome: "pending", retry: { body: retryBody, key: "k-1" } }));
    first.unmount();

    // Same tab, another account (the previous one was not signed out cleanly).
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: { ...meBody, user: { ...adminUser, id: "u2", username: "bob" } } } });
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    expect(screen.queryByRole("button", { name: /^Recent/ })).not.toBeInTheDocument();
    expect(screen.getByTestId("added-count")).toHaveTextContent("0");
  });

  it("session loss (401) keeps the same user's pending retries for after re-login (R2-06)", async () => {
    const m = mockApi({ ...loggedIn });
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    act(() => void recordItem({ code: "9780000000026", title: null, outcome: "pending", retry: { body: retryBody, key: "k-2" } }));
    expect(scanKeys()).toHaveLength(1);
    m.set("GET /api/v1/locations", { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "no", details: {}, hint: null, request_id: "r" } } });
    await act(async () => {
      await api.GET("/api/v1/locations", { params: { query: {} } } as never).catch(() => undefined);
    });
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Recent/ })).not.toBeInTheDocument());
    expect(scanKeys()).toHaveLength(1);
    expect(JSON.stringify(Object.entries(sessionStorage))).toContain("k-2");
  });

  it("a different user binding after session loss purges the previous user's retries", async () => {
    const m = mockApi({ ...loggedIn });
    const first = renderApp("/scan");
    await screen.findByLabelText("Enter code");
    act(() => void recordItem({ code: "9780000000026", title: null, outcome: "pending", retry: { body: retryBody, key: "k-3" } }));
    m.set("GET /api/v1/locations", { status: 401, body: { error: { code: "UNAUTHENTICATED", message: "no", details: {}, hint: null, request_id: "r" } } });
    await act(async () => {
      await api.GET("/api/v1/locations", { params: { query: {} } } as never).catch(() => undefined);
    });
    first.unmount();
    mockApi({ ...loggedIn, "GET /api/v1/auth/me": { body: { ...meBody, user: { ...adminUser, id: "u2", username: "bob" } } } });
    renderApp("/scan");
    await screen.findByLabelText("Enter code");
    await waitFor(() => expect(JSON.stringify(Object.entries(sessionStorage))).not.toContain("k-3"));
  });
});

describe("R1-06: the plain-HTTP notice links to the in-app HTTPS guide", () => {
  it("links to /help/https, which lists the options", async () => {
    mockApi({ ...loggedIn });
    const user = userEvent.setup();
    renderApp("/scan");
    const link = await screen.findByRole("link", { name: /HTTPS setup guide/ });
    expect(link).toHaveAttribute("href", "/help/https");
    await user.click(link);
    expect(await screen.findByRole("heading", { name: /HTTPS/ })).toBeInTheDocument();
    expect(screen.getByText(/Tailscale Serve/)).toBeInTheDocument();
    expect(screen.getByText(/reverse proxy/i)).toBeInTheDocument();
    expect(screen.getByText(/TLS_CERT_FILE/)).toBeInTheDocument();
    expect(screen.getByText(/photo/i)).toBeInTheDocument();
  });
});
