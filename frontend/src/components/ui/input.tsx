import * as React from "react";
import { cn } from "@/lib/utils";

const field =
  "min-h-11 w-full rounded-md border bg-card px-3 py-2 text-base placeholder:text-muted-foreground aria-[invalid=true]:border-danger sm:text-sm";

export function Input({ className, ...props }: React.ComponentProps<"input">) {
  return <input className={cn(field, className)} {...props} />;
}

export function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return <textarea className={cn(field, "min-h-24", className)} {...props} />;
}

export function Select({ className, ...props }: React.ComponentProps<"select">) {
  return <select className={cn(field, className)} {...props} />;
}
