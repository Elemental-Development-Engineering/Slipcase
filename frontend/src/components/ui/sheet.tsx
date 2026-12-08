import { useId, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useModalFocus } from "@/components/ui/modal-focus";
import { cn } from "@/lib/utils";

type SheetProps = {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  fallbackFocus?: RefObject<HTMLElement | null>;
};

export function Sheet({ open, onClose, title, description, children, footer, className, fallbackFocus }: SheetProps) {
  const titleId = useId();
  const descriptionId = useId();
  const ref = useModalFocus(open, onClose, fallbackFocus);

  if (!open) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-end bg-black/60 md:items-stretch md:justify-end"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        tabIndex={-1}
        className={cn(
          "pb-safe flex max-h-[85dvh] w-full min-w-0 flex-col overflow-hidden rounded-t-2xl border-t bg-card text-foreground shadow-xl",
          "md:h-full md:max-h-none md:max-w-md md:rounded-none md:rounded-l-2xl md:border-t-0 md:border-l",
          className,
        )}
      >
        <div aria-hidden className="mx-auto mt-2 h-1 w-9 shrink-0 rounded-full bg-border-strong md:hidden" />
        <header className="flex shrink-0 items-start justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="min-w-0 self-center [overflow-wrap:anywhere]">
            <h2 id={titleId} className="font-serif text-xl font-semibold">{title}</h2>
            {description && <p id={descriptionId} className="mt-1 text-sm text-muted-foreground">{description}</p>}
          </div>
          <Button type="button" variant="ghost" aria-label="Close" className="shrink-0 p-0" onClick={onClose}>
            <X aria-hidden className="size-5" />
          </Button>
        </header>
        <div className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3 sm:px-6">{children}</div>
        {footer != null && <footer className="min-w-0 shrink-0 border-t px-4 py-3 sm:px-6">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}
