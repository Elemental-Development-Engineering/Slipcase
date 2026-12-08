import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

type FilterChipProps = ComponentProps<"button"> & { active: boolean };

export function FilterChip({ active, children, className, ...props }: FilterChipProps) {
  return (
    <button
      type="button"
      {...props}
      aria-pressed={active}
      className={cn(
        "inline-flex min-h-11 min-w-11 max-w-full items-center justify-center gap-2 rounded-full border px-3 py-2 text-sm font-medium wrap-anywhere transition-colors disabled:pointer-events-none disabled:opacity-50",
        active ? "border-accent bg-accent-soft text-accent" : "border-border-strong bg-card text-foreground hover:bg-muted",
        className,
      )}
    >
      {children}
    </button>
  );
}

export function ActiveFilterPill({ label, onRemove, className }: { label: string; onRemove: () => void; className?: string }) {
  return (
    <button
      type="button"
      aria-label={`Remove ${label} filter`}
      onClick={onRemove}
      className={cn(
        "inline-flex min-h-11 min-w-11 max-w-full items-center gap-2 rounded-full border border-accent bg-accent-soft px-3 py-2 text-sm font-medium text-accent hover:bg-card",
        className,
      )}
    >
      <span className="min-w-0 wrap-anywhere">{label}</span>
      <span aria-hidden className="shrink-0 text-lg leading-none">×</span>
    </button>
  );
}
