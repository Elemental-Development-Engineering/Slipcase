import type { KeyboardEvent } from "react";
import { cn } from "@/lib/utils";

type SegmentedTabsProps<T extends string> = {
  items: readonly { id: T; label: string; count?: number; dot?: boolean }[];
  value: T;
  onChange: (id: T) => void;
  ariaLabel: string;
  idPrefix?: string;
  panelIdPrefix?: string;
  fit?: boolean;
};

export function SegmentedTabs<T extends string>({ items, value, onChange, ariaLabel, idPrefix, panelIdPrefix, fit }: SegmentedTabsProps<T>) {
  const selectedIndex = Math.max(items.findIndex((item) => item.id === value), 0);

  function onTabKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    let next: number;
    switch (event.key) {
      case "ArrowLeft":
        next = (index - 1 + items.length) % items.length;
        break;
      case "ArrowRight":
        next = (index + 1) % items.length;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = items.length - 1;
        break;
      default:
        return;
    }

    event.preventDefault();
    const tab = event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next];
    tab?.focus();
    const item = items[next];
    if (item && item.id !== value) onChange(item.id);
  }

  return (
    <div role="tablist" aria-label={ariaLabel} className={cn("flex w-full min-w-0 gap-1 rounded-2xl border bg-muted p-1", !fit && "no-scrollbar overflow-x-auto overscroll-x-contain")}>
      {items.map((item, index) => {
        const selected = index === selectedIndex;
        return (
          <button
            key={item.id}
            id={idPrefix ? `${idPrefix}-${item.id}` : undefined}
            type="button"
            role="tab"
            tabIndex={selected ? 0 : -1}
            aria-selected={selected}
            aria-description={item.dot ? "Open metadata suggestions" : undefined}
            aria-controls={panelIdPrefix === undefined ? undefined : `${panelIdPrefix}-${item.id}`}
            onClick={() => onChange(item.id)}
            onKeyDown={(event) => onTabKeyDown(event, index)}
            className={cn(
              "inline-flex min-h-11 min-w-11 items-center justify-center rounded-full border border-transparent font-medium focus-visible:-outline-offset-2",
              fit ? "flex-1 flex-wrap content-center gap-x-1 px-0.5 py-1 text-xs leading-tight sm:gap-x-1.5 sm:px-3 sm:text-sm" : "shrink-0 gap-1.5 px-3 text-sm whitespace-nowrap",
              selected ? "border-accent bg-accent-soft text-accent shadow-xs" : "text-muted-foreground hover:bg-card hover:text-foreground",
            )}
          >
            {item.dot && <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-accent" data-testid="tab-dot" />}
            <span>{item.label}</span>
            {item.count !== undefined && (
              <>
                {" "}
                <span className="rounded-full bg-card px-1.5 text-xs tabular-nums">{item.count}</span>
              </>
            )}
          </button>
        );
      })}
    </div>
  );
}
