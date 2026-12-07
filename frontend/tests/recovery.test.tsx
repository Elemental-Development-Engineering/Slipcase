import { onlineManager } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { ErrorBoundary, LazyRoute } from "@/components/ErrorBoundary";
import { safeHttpUrl } from "@/lib/safe-http-url";
import { apiError, loggedIn, meBody, mockApi, renderApp } from "./helpers";

it("recovers a failed render on retry and offers a full reload", async () => {
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  let failed = true;
  function Page() {
    if (failed) throw new Error("Chunk failed");
    return <p>Recovered page</p>;
  }
  try {
    render(<ErrorBoundary><Page /></ErrorBoundary>);
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
    failed = false;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(screen.getByText("Recovered page")).toBeInTheDocument();
  } finally {
    log.mockRestore();
  }
});

it("loads a fresh route chunk when a rejected import is retried", async () => {
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  const load = vi.fn(async () => ({ default: () => <p>Scanner loaded</p> })).mockRejectedValueOnce(new Error("Offline"));
  try {
    render(<LazyRoute load={load} />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Scanner loaded")).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(2);
  } finally {
    log.mockRestore();
  }
});

it.each([undefined, null, "", "/relative", "//example.com", "javascript:void(0)", "data:text/plain,hello", "file:///tmp/book"])(
  "rejects a non-HTTP website %s", (url) => expect(safeHttpUrl(url)).toBeNull(),
);
it.each(["https://example.com/terms", "http://example.com/terms"])("accepts %s", (url) => expect(safeHttpUrl(url)).toBe(url));

it.each(["me", "setup"])("recovers the protected route after a %s outage", async (route) => {
  const outage = apiError(500, "UNAVAILABLE", "Try later.");
  const api = mockApi({
    ...loggedIn,
    "GET /api/v1/auth/me": route === "me" ? outage : apiError(401, "UNAUTHENTICATED", "Sign in"),
    "GET /api/v1/setup": outage,
  });
  renderApp("/account");
  await screen.findByText(/Could not reach the server/);
  expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  if (route === "me") {
    api.set("GET /api/v1/auth/me", { body: meBody });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByRole("heading", { name: "Account" });
    expect(api.callsTo("GET /api/v1/setup")).toHaveLength(0);
  } else {
    api.set("GET /api/v1/setup", { body: { setup_required: false } });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByLabelText("Password");
  }
});


it("shows recovery when the browser starts offline", async () => {
  mockApi({ "GET /api/v1/auth/me": () => { throw new TypeError("Offline"); } });
  onlineManager.setOnline(false);
  try {
    renderApp("/library");
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  } finally {
    onlineManager.setOnline(true);
  }
});

it("renders a provider's non-HTTP website as plain text", async () => {
  const website = "data:text/plain,example";
  mockApi({
    ...loggedIn,
    "GET /api/v1/digital-providers/P1": { body: { id: "P1", label: "Home NAS", kind: "LOCAL_STORAGE", website_url: website, holding_count: 0 } },
  });
  renderApp("/providers/P1");
  expect(await screen.findByText(website)).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: website })).not.toBeInTheDocument();
});
