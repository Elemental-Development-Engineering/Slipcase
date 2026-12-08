import { describe, expect, it } from "vitest";
import { defaultTheme, transitionCopy, transitionTheme, type CopyState, type ThemeState } from "../src/lib/ui-machines";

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
