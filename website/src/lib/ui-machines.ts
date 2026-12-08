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

export const INTERFACE_SCREENS = ["home", "library", "work", "scan", "activity", "review"] as const;
export type InterfaceScreenId = typeof INTERFACE_SCREENS[number];
export type InterfaceState = {
  [Screen in InterfaceScreenId]: { screen: Screen };
}[InterfaceScreenId];
export type InterfaceEvent =
  | { type: "SELECT_SCREEN"; screen: string }
  | { type: "STEP_SCREEN"; direction: "prev" | "next" | "first" | "last" };

export function createInitialInterfaceState(): InterfaceState {
  return { screen: INTERFACE_SCREENS[0] };
}

export function transitionInterface(state: InterfaceState, event: InterfaceEvent): InterfaceState {
  let screen: InterfaceScreenId | undefined;
  switch (event.type) {
    case "SELECT_SCREEN":
      screen = INTERFACE_SCREENS.find(id => id === event.screen);
      break;
    case "STEP_SCREEN": {
      const count = INTERFACE_SCREENS.length;
      const index = INTERFACE_SCREENS.indexOf(state.screen);
      switch (event.direction) {
        case "prev": screen = INTERFACE_SCREENS[(index - 1 + count) % count]; break;
        case "next": screen = INTERFACE_SCREENS[(index + 1) % count]; break;
        case "first": screen = INTERFACE_SCREENS[0]; break;
        case "last": screen = INTERFACE_SCREENS[count - 1]; break;
      }
      break;
    }
  }
  return screen === undefined || screen === state.screen ? state : { screen };
}
