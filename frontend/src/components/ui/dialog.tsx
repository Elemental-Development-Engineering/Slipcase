import { useId, type ReactNode, type RefObject } from "react";
import { useModalFocus } from "@/components/ui/modal-focus";
import { cn } from "@/lib/utils";

/**
 * Modal dialog with focus management: focus moves in on open, Tab cycles inside, Escape and a click
 * on the backdrop close it, and focus returns to the element that opened it.
 */
export function Dialog({ open, onClose, title, children, className, fallbackFocus }: { open: boolean; onClose: () => void; title: string; children: ReactNode; className?: string; fallbackFocus?: RefObject<HTMLElement | null> }) {
  const ref = useModalFocus(open, onClose, fallbackFocus);
  const titleId = useId();

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className={cn("flex max-h-full w-full min-w-0 max-w-lg flex-col gap-3 overflow-auto overscroll-contain rounded-xl border bg-card p-4 shadow-xl", className)}
      >
        <h2 id={titleId} className="text-lg font-semibold [overflow-wrap:anywhere]">
          {title}
        </h2>
        {children}
      </div>
    </div>
  );
}
