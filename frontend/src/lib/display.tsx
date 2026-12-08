import { createContext, useContext, useEffect, useLayoutEffect, useReducer, type Dispatch, type ReactNode } from "react";

export const DISPLAY_THEMES = ["system", "light", "dark", "amoled"] as const;
export const DISPLAY_ACCENTS = ["teal", "terracotta", "indigo", "forest", "plum"] as const;
export const LIBRARY_VIEW_MODES = ["cozy", "compact", "list", "table"] as const;

export type DisplayTheme = (typeof DISPLAY_THEMES)[number];
export type DisplayAccent = (typeof DISPLAY_ACCENTS)[number];
export type LibraryViewMode = (typeof LIBRARY_VIEW_MODES)[number];

export type DisplayPreferences = {
  theme: DisplayTheme;
  accent: DisplayAccent;
  libraryView: LibraryViewMode;
  sidebarCollapsed: boolean;
};

export type DisplayAction =
  | { type: "set_theme"; theme: DisplayTheme }
  | { type: "set_accent"; accent: DisplayAccent }
  | { type: "set_library_view"; libraryView: LibraryViewMode }
  | { type: "toggle_sidebar" }
  | { type: "set_sidebar_collapsed"; sidebarCollapsed: boolean }
  | { type: "reset" };

export const DEFAULT_DISPLAY_PREFERENCES: Readonly<DisplayPreferences> = Object.freeze({
  theme: "system",
  accent: "teal",
  libraryView: "cozy",
  sidebarCollapsed: false,
});

const STORAGE_KEY = "slipcase.display.v1";

export function displayReducer(state: DisplayPreferences, action: DisplayAction): DisplayPreferences {
  switch (action.type) {
    case "set_theme":
      return { ...state, theme: action.theme };
    case "set_accent":
      return { ...state, accent: action.accent };
    case "set_library_view":
      return { ...state, libraryView: action.libraryView };
    case "toggle_sidebar":
      return { ...state, sidebarCollapsed: !state.sidebarCollapsed };
    case "set_sidebar_collapsed":
      return { ...state, sidebarCollapsed: action.sidebarCollapsed };
    case "reset":
      return DEFAULT_DISPLAY_PREFERENCES;
  }
}

function isChoice<T extends string>(choices: readonly T[], value: unknown): value is T {
  return choices.some((choice) => choice === value);
}

function readPreferences(): DisplayPreferences {
  const defaults = DEFAULT_DISPLAY_PREFERENCES;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === null) return defaults;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return defaults;
    const { theme, accent, libraryView, sidebarCollapsed } = parsed as Partial<Record<keyof DisplayPreferences, unknown>>;
    return {
      theme: isChoice(DISPLAY_THEMES, theme) ? theme : defaults.theme,
      accent: isChoice(DISPLAY_ACCENTS, accent) ? accent : defaults.accent,
      libraryView: isChoice(LIBRARY_VIEW_MODES, libraryView) ? libraryView : defaults.libraryView,
      sidebarCollapsed: typeof sidebarCollapsed === "boolean" ? sidebarCollapsed : defaults.sidebarCollapsed,
    };
  } catch {
    return defaults;
  }
}

type DisplayContextValue = {
  preferences: DisplayPreferences;
  dispatch: Dispatch<DisplayAction>;
};

const DisplayContext = createContext<DisplayContextValue>({
  preferences: DEFAULT_DISPLAY_PREFERENCES,
  dispatch: () => undefined,
});

export function DisplayProvider({ children }: { children: ReactNode }) {
  const [preferences, dispatch] = useReducer(displayReducer, undefined, readPreferences);
  const { theme, accent } = preferences;

  useLayoutEffect(() => {
    const root = document.documentElement;
    const previousTheme = root.dataset.theme;
    const previousDark = root.classList.contains("dark");
    const query = theme === "system" ? window.matchMedia?.("(prefers-color-scheme: dark)") : undefined;

    function applyTheme(systemDark: boolean) {
      const resolved = theme === "system" ? (systemDark ? "dark" : "light") : theme;
      root.dataset.theme = resolved;
      root.classList.toggle("dark", resolved !== "light");
    }

    const onSchemeChange = (event: MediaQueryListEvent) => applyTheme(event.matches);
    applyTheme(query?.matches ?? false);
    query?.addEventListener("change", onSchemeChange);
    return () => {
      query?.removeEventListener("change", onSchemeChange);
      if (previousTheme === undefined) delete root.dataset.theme;
      else root.dataset.theme = previousTheme;
      root.classList.toggle("dark", previousDark);
    };
  }, [theme]);

  useLayoutEffect(() => {
    const root = document.documentElement;
    const previousAccent = root.dataset.accent;
    root.dataset.accent = accent;
    return () => {
      if (previousAccent === undefined) delete root.dataset.accent;
      else root.dataset.accent = previousAccent;
    };
  }, [accent]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(preferences));
    } catch {
      // Preferences still apply for the current session when storage is unavailable.
    }
  }, [preferences]);

  return <DisplayContext.Provider value={{ preferences, dispatch }}>{children}</DisplayContext.Provider>;
}

export function useDisplay() {
  return useContext(DisplayContext);
}
