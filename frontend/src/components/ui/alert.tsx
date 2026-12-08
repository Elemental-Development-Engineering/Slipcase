import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const alertVariants = cva("rounded-xl border p-3 text-sm shadow-xs", {
  variants: {
    variant: {
      info: "bg-muted",
      warning: "bg-warn-bg text-warn",
      danger: "border-danger bg-danger-bg text-danger",
    },
  },
  defaultVariants: { variant: "info" },
});

export interface AlertProps extends React.ComponentProps<"div">, VariantProps<typeof alertVariants> {}

export function Alert({ className, variant, ...props }: AlertProps) {
  return <div role={variant === "danger" ? "alert" : "status"} className={cn(alertVariants({ variant }), className)} {...props} />;
}

/**
 * A confirmation such as "Time zone saved.": the live region is always in the page, so a screen
 * reader announces the text when it appears (a region inserted together with its text often is
 * not), and it stays until the next change.
 */
export function LiveStatus({ message, className }: { message: React.ReactNode; className?: string }) {
  return (
    <div role="status" aria-live="polite" className={className}>
      {message ? <div className={alertVariants({ variant: "info" })}>{message}</div> : null}
    </div>
  );
}
