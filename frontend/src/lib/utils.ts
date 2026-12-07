import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/**
 * An underlined text link that is a 44 px tap target below the `sm` breakpoint (the spec's phone rule):
 * for links that stand alone in a line, heading or row, not words inside a running sentence.
 */
export const tapLink = "underline max-sm:inline-flex max-sm:min-h-11 max-sm:min-w-11 max-sm:items-center max-sm:justify-center";
