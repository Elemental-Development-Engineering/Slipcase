import type { RefObject } from "react";
import {
  DISPLAY_ACCENTS,
  DISPLAY_THEMES,
  LIBRARY_VIEW_MODES,
  useDisplay,
  type DisplayAccent,
  type DisplayTheme,
  type LibraryViewMode,
} from "@/lib/display";
import { Button } from "@/components/ui/button";
import { FilterChip } from "@/components/ui/chip";
import { Sheet } from "@/components/ui/sheet";

const themeLabels: Record<DisplayTheme, string> = {
  system: "System",
  light: "Paper Light",
  dark: "Slate Dark",
  amoled: "AMOLED",
};

const accentLabels: Record<DisplayAccent, string> = {
  teal: "Teal",
  terracotta: "Terracotta",
  indigo: "Indigo",
  forest: "Forest",
  plum: "Plum",
};

const libraryViewLabels: Record<LibraryViewMode, string> = {
  cozy: "Cozy grid",
  compact: "Compact grid",
  list: "List",
  table: "Table",
};

export function DisplayControls() {
  const { preferences, dispatch } = useDisplay();

  return (
    <div className="flex flex-col gap-5">
      <fieldset className="min-w-0">
        <legend className="mb-2 text-sm font-medium">Theme</legend>
        <div className="grid grid-cols-2 gap-2">
          {DISPLAY_THEMES.map((theme) => (
            <FilterChip
              key={theme}
              active={preferences.theme === theme}
              data-autofocus={preferences.theme === theme ? "" : undefined}
              className="rounded-xl"
              onClick={() => dispatch({ type: "set_theme", theme })}
            >
              {themeLabels[theme]}
            </FilterChip>
          ))}
        </div>
      </fieldset>
      <fieldset className="min-w-0">
        <legend className="mb-2 text-sm font-medium">Accent</legend>
        <div className="flex flex-wrap gap-2">
          {DISPLAY_ACCENTS.map((accent) => (
            <FilterChip key={accent} active={preferences.accent === accent} onClick={() => dispatch({ type: "set_accent", accent })}>
              <span aria-hidden data-accent={accent} className="size-3.5 shrink-0 rounded-full bg-accent" />
              {accentLabels[accent]}
            </FilterChip>
          ))}
        </div>
      </fieldset>
      <fieldset className="min-w-0">
        <legend className="mb-2 text-sm font-medium">Default library layout</legend>
        <div className="grid grid-cols-2 gap-2">
          {LIBRARY_VIEW_MODES.map((libraryView) => (
            <FilterChip
              key={libraryView}
              active={preferences.libraryView === libraryView}
              onClick={() => dispatch({ type: "set_library_view", libraryView })}
            >
              {libraryViewLabels[libraryView]}
            </FilterChip>
          ))}
        </div>
      </fieldset>
    </div>
  );
}

export function DisplaySheet({ open, onClose, fallbackFocus }: { open: boolean; onClose: () => void; fallbackFocus?: RefObject<HTMLElement | null> }) {
  const { dispatch } = useDisplay();

  return (
    <Sheet
      open={open}
      onClose={onClose}
      fallbackFocus={fallbackFocus}
      title="Display preferences"
      footer={<Button type="button" variant="outline" onClick={() => dispatch({ type: "reset" })}>Reset to defaults</Button>}
    >
      <DisplayControls />
    </Sheet>
  );
}
