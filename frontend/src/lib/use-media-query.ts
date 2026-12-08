import { useSyncExternalStore } from "react";

const DESKTOP_QUERY = "(min-width: 768px)";

function desktopMedia() {
  return typeof window === "undefined" ? undefined : window.matchMedia?.(DESKTOP_QUERY);
}

function subscribe(onChange: () => void) {
  const media = desktopMedia();
  media?.addEventListener?.("change", onChange);
  return () => media?.removeEventListener?.("change", onChange);
}

function getSnapshot() {
  return desktopMedia()?.matches ?? false;
}

export function useIsDesktop() {
  return useSyncExternalStore(subscribe, getSnapshot, () => false);
}
