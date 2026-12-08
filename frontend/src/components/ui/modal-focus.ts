import { useLayoutEffect, useRef, type RefObject } from "react";

const FOCUSABLE = 'a[href], area[href], button, input:not([type="hidden"]), select, textarea, iframe, summary, [contenteditable="true"], [tabindex]';
const openModals: HTMLElement[] = [];

function canFocus(element: HTMLElement): boolean {
  if (element.matches(":disabled") || element.closest("[hidden], [inert]")) return false;
  return element.checkVisibility?.({ visibilityProperty: true }) ?? true;
}

function tabStops(dialog: HTMLElement): HTMLElement[] {
  return [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((element) => element.tabIndex >= 0 && canFocus(element));
}

export function useModalFocus(open: boolean, onClose: () => void, fallbackFocus?: RefObject<HTMLElement | null>) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  useLayoutEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;

    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusFirst = () => {
      const autofocus = [...dialog.querySelectorAll<HTMLElement>("[data-autofocus]")].find(canFocus);
      autofocus?.focus();
      if (document.activeElement === autofocus) return;
      (tabStops(dialog)[0] ?? dialog).focus();
    };

    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || openModals.at(-1) !== dialog) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;

      const items = tabStops(dialog);
      const first = items[0];
      const last = items.at(-1);
      const active = document.activeElement;
      const onTabStop = items.some((item) => item === active);

      if (!onTabStop || active === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last ?? dialog : first ?? dialog).focus();
      }
    }

    function onFocusIn(event: FocusEvent) {
      if (openModals.at(-1) === dialog && event.target instanceof Node && !dialog.contains(event.target)) focusFirst();
    }

    openModals.push(dialog);
    focusFirst();
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("focusin", onFocusIn);
    return () => {
      const wasTopModal = openModals.at(-1) === dialog;
      openModals.splice(openModals.indexOf(dialog), 1);
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("focusin", onFocusIn);
      if (!wasTopModal) return;

      if (opener?.isConnected && opener !== document.body && canFocus(opener)) {
        opener.focus();
        return;
      }
      const fallback = fallbackFocus?.current;
      if (fallback?.isConnected && canFocus(fallback)) {
        fallback.focus();
        return;
      }
      if (!fallbackFocus) return;

      // If closing also replaces the trigger, React attaches the new ref after layout cleanup.
      const remainingModal = openModals.at(-1);
      queueMicrotask(() => {
        if (openModals.at(-1) !== remainingModal || document.activeElement !== document.body) return;
        const target = fallbackFocus.current;
        if (target?.isConnected && canFocus(target)) target.focus();
      });
    };
  }, [open, fallbackFocus]);

  return dialogRef;
}
