import { statSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { screenshots } from "../src/data/screenshots";
import {
  createInitialInterfaceState, defaultTheme, INTERFACE_SCREENS, transitionCopy, transitionInterface, transitionTheme,
  type CopyState, type InterfaceEvent, type InterfaceState, type ThemeState,
} from "../src/lib/ui-machines";

const themes: ThemeState[] = [defaultTheme,
  { source: "stored", mode: "dark" }, { source: "stored", mode: "light" },
  { source: "user", mode: "dark" }, { source: "user", mode: "light" },
];
describe.each(themes)("theme from $source/$mode", state => {
  it.each([null, "", "auto", "LIGHT", "unknown"])("defaults for %s", value => {
    expect(transitionTheme(state, { type: "restore", value })).toEqual(defaultTheme);
  });
  it.each(["dark", "light"] as const)("restores %s", value => {
    expect(transitionTheme(state, { type: "restore", value })).toEqual({ mode: value, source: "stored" });
  });
  it("records an explicit toggle", () => {
    expect(transitionTheme(state, { type: "toggle" })).toEqual({
      mode: state.mode === "dark" ? "light" : "dark", source: "user",
    });
  });
});

const copyStates: CopyState[] = [{ status: "idle" }, { status: "copied", commandId: "install" }, { status: "failed", commandId: "install" }];
describe.each(copyStates)("copy from $status", state => {
  it.each(["install", "agent"])("accepts a new result for %s", commandId => {
    expect(transitionCopy(state, { type: "success", commandId })).toEqual({ status: "copied", commandId });
    expect(transitionCopy(state, { type: "failure", commandId })).toEqual({ status: "failed", commandId });
  });
  it("expires its own feedback", () => {
    expect(transitionCopy(state, { type: "reset", commandId: "install" })).toEqual({ status: "idle" });
  });
  it("ignores another command's reset", () => {
    expect(transitionCopy(state, { type: "reset", commandId: "agent" })).toBe(state);
  });
});

it("starts the interface on Home", () => {
  expect(createInitialInterfaceState()).toEqual({ screen: "home" });
});

const interfaceSteps = [
  { screen: "home", prev: "review", next: "library" },
  { screen: "library", prev: "home", next: "work" },
  { screen: "work", prev: "library", next: "scan" },
  { screen: "scan", prev: "work", next: "activity" },
  { screen: "activity", prev: "scan", next: "review" },
  { screen: "review", prev: "activity", next: "home" },
] as const;

describe.each(interfaceSteps)("interface from $screen", ({ screen, prev, next }) => {
  const state: InterfaceState = { screen };
  it.each(INTERFACE_SCREENS)("selects %s", target => {
    const result = transitionInterface(state, { type: "SELECT_SCREEN", screen: target });
    expect(result).toEqual({ screen: target });
    if (target === screen) expect(result).toBe(state);
  });
  it.each([["prev", prev], ["next", next], ["first", "home"], ["last", "review"]] as const)(
    "steps %s to %s",
    (direction, target) => {
      const result = transitionInterface(state, { type: "STEP_SCREEN", direction });
      expect(result).toEqual({ screen: target });
      if (target === screen) expect(result).toBe(state);
    },
  );
  it.each(["", "Home", "settings"])("ignores an invalid screen id %j", target => {
    expect(transitionInterface(state, { type: "SELECT_SCREEN", screen: target })).toBe(state);
  });
  it("ignores malformed step directions and unknown event types", () => {
    const invalidStep = { type: "STEP_SCREEN", direction: "forward" } as unknown as InterfaceEvent;
    const invalidEvent = { type: "RESET_SCREEN" } as unknown as InterfaceEvent;
    expect(transitionInterface(state, invalidStep)).toBe(state);
    expect(transitionInterface(state, invalidEvent)).toBe(state);
  });
});

describe("interface screenshot assets", () => {
  it("keeps the metadata in navigation order", () => {
    expect(INTERFACE_SCREENS).toEqual(interfaceSteps.map(({ screen }) => screen));
    expect(screenshots.map(({ id }) => id)).toEqual(INTERFACE_SCREENS);
    expect(screenshots.map(({ num }) => num)).toEqual(["01", "02", "03", "04", "05", "06"]);
  });

  const variants = [
    ["desktopDark", "desktop-dark"], ["desktopLight", "desktop-light"],
    ["phoneDark", "phone-dark"], ["phoneLight", "phone-light"],
  ] as const;

  it.each(screenshots.flatMap(screen => variants.map(([key, variant]) => ({
    path: screen[key], expected: `/screenshots/${screen.id}-${variant}.webp`,
  }))))("ships $path", ({ path, expected }) => {
    expect(path).toBe(expected);
    const file = statSync(new URL(`../public${path}`, import.meta.url));
    expect(file.isFile()).toBe(true);
    expect(file.size).toBeGreaterThan(0);
  });
});
