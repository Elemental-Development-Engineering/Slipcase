export type ThemeMode = "dark" | "light";
export type ThemeState =
  | { mode: "dark"; source: "default" }
  | { mode: ThemeMode; source: "stored" }
  | { mode: ThemeMode; source: "user" };

export const defaultTheme = { mode: "dark", source: "default" } as const;
type ThemeEvent = { type: "restore"; value: string | null } | { type: "toggle" };

export function transitionTheme(state: ThemeState, event: ThemeEvent): ThemeState {
  if (event.type === "toggle") {
    return { mode: state.mode === "dark" ? "light" : "dark", source: "user" };
  }
  return event.value === "dark" || event.value === "light"
    ? { mode: event.value, source: "stored" }
    : defaultTheme;
}

export type CopyState =
  | { status: "idle" }
  | { status: "copied"; commandId: string }
  | { status: "failed"; commandId: string };

type CopyEvent =
  | { type: "success"; commandId: string }
  | { type: "failure"; commandId: string }
  | { type: "reset"; commandId: string };

export function transitionCopy(state: CopyState, event: CopyEvent): CopyState {
  switch (event.type) {
    case "success": return { status: "copied", commandId: event.commandId };
    case "failure": return { status: "failed", commandId: event.commandId };
    case "reset":
      return state.status !== "idle" && state.commandId === event.commandId ? { status: "idle" } : state;
  }
}
