import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex min-h-11 min-w-11 items-center justify-center gap-2 rounded-xl px-4 text-sm font-medium transition-colors disabled:pointer-events-none disabled:opacity-50",
  {
    variants: {
      variant: {
        default: "bg-accent text-accent-foreground shadow-xs hover:inset-ring-2 hover:inset-ring-accent-foreground/35",
        outline: "border border-[color:color-mix(in_srgb,var(--border-strong)_82%,var(--foreground))] bg-card shadow-xs hover:bg-muted",
        ghost: "hover:bg-muted",
        danger: "bg-danger text-background shadow-xs hover:inset-ring-2 hover:inset-ring-background/35",
      },
      size: { default: "", sm: "px-3 sm:min-h-9 sm:min-w-0" },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement>, VariantProps<typeof buttonVariants> {
  asChild?: boolean;
  ref?: React.Ref<HTMLButtonElement>;
}

export function Button({ className, variant, size, asChild, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  return <Comp className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
