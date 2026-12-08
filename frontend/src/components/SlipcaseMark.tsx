import type { ComponentProps } from "react";

type SlipcaseMarkProps = Pick<ComponentProps<"svg">, "className" | "aria-hidden">;

export function SlipcaseMark({ className, "aria-hidden": ariaHidden = true }: SlipcaseMarkProps) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" className={className} aria-hidden={ariaHidden}>
      <path fill="#1a6b6e" d="m2 6 6-4 18 2-5 4v20l-5 3L2 28z" />
      <path fill="#d4a359" d="m18 7 7-4 5 1v22l-7 4-5-1z" />
      <path fill="#935e15" d="m26 7 4-3v22l-4 3z" />
      <path fill="#38b2ac" d="m2 6 20 2v6c-3.5-.4-5 1-5 3.3s1.7 4.1 5 4.5V31L2 28z" />
      <path fill="#1a6b6e" d="m5 7 2 .2v20.4l-2-.3z" />
    </svg>
  );
}
