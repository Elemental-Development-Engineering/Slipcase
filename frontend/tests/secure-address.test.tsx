import { afterEach, describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import { loggedIn, mockApi, renderApp } from "./helpers";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

describe("HTTPS scanning guidance", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("the HTTPS guide leads with ./slipcase https on for Tailscale and keeps the manual form as 'by hand'", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(true);
    mockApi({ ...loggedIn });
    renderApp("/help/https");
    const item = (await screen.findByText("Tailscale")).closest("li")!;
    const text = item.textContent!;
    expect(text).toContain("./slipcase https on");
    expect(text).toMatch(/By hand/);
    expect(text.indexOf("./slipcase https on")).toBeLessThan(text.indexOf("BASE_URL"));
    // The helper registers the *.ts.net name itself (slipcase-admin hosts add): nothing to add by hand.
    expect(text).toMatch(/adds that name to Settings → Other addresses for you/);
  });

  it("the scan notice keeps the HTTPS guide link out of the running text (on a phone a tall inline link spreads the lines)", async () => {
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    mockApi({ ...loggedIn });
    renderApp("/scan");
    const guide = await screen.findByRole("link", { name: "HTTPS setup guide" });
    const sentence = screen.getByText(/Live scanning needs a secure \(HTTPS\) connection/);
    expect(sentence.contains(guide)).toBe(false);
  });
});
