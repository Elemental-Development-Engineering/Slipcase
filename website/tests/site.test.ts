import { afterEach, describe, expect, it, vi } from "vitest";

async function loadSite(basePath?: string, runtimeBase?: string) {
  vi.resetModules();
  vi.stubEnv("BASE_PATH", basePath);
  vi.stubEnv("BASE_URL", runtimeBase);
  return import("../src/config/site");
}

afterEach(() => vi.unstubAllEnvs());

describe("site base paths", () => {
  it.each([
    [undefined, "/Slipcase"],
    ["Slipcase", "/Slipcase"],
    ["/Slipcase/", "/Slipcase"],
    ["", "/"],
    ["/", "/"],
  ])("normalizes BASE_PATH %s to %s", async (input, expected) => {
    const { BASE_PATH, DOCS_ROOT, withBase } = await loadSite(input);

    expect(BASE_PATH).toBe(expected);
    const prefix = expected === "/" ? "" : expected;
    expect(withBase(DOCS_ROOT)).toBe(`${prefix}/docs/what-is-slipcase/`);
    expect(withBase("/")).toBe(`${prefix}/`);
  });

  it("prefers the Astro base URL and preserves the query and fragment", async () => {
    const { withBase } = await loadSite("/Slipcase", "/custom/");

    expect(withBase("docs//overview/?next=https://example.com/#details")).toBe(
      "/custom/docs/overview/?next=https://example.com/#details",
    );
    expect(withBase("/favicon.svg")).toBe("/custom/favicon.svg");
  });

  it.each(["https://example.com/path", "//example.com/path", "#details", "?page=2"])(
    "preserves %s",
    async (path) => {
      const { withBase } = await loadSite("/Slipcase");

      expect(withBase(path)).toBe(path);
    },
  );
});
