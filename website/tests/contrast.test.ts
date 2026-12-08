import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

const css = readFileSync(new URL("../src/styles/tokens.css", import.meta.url), "utf8");

function luminance(hex: string) {
  const [r, g, b] = [1, 3, 5].map(start => {
    const channel = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

it.each(["dark", "light"])("keeps %s text, badge, and button colors at AA contrast", theme => {
  const block = css.split(`:root[data-theme="${theme}"] {`)[1].split("}")[0];
  const colors = Object.fromEntries(Array.from(
    block.matchAll(/--sc-([\w-]+): (#[\da-f]{6});/g),
    ([, name, hex]) => [name, luminance(hex)],
  ));
  function check(foreground: string, background: string) {
    const a = colors[foreground], b = colors[background];
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    expect(ratio, `${foreground} on ${background}`).toBeGreaterThanOrEqual(4.5);
  }
  for (const background of ["bg", "bg-elevated", "surface", "surface-2", "accent-soft", "brass-soft"]) {
    for (const foreground of ["text", "text-muted", "text-subtle", "accent", "brass", "success", "danger"]) {
      check(foreground, background);
    }
  }
  check("accent-fg", "accent");
});
