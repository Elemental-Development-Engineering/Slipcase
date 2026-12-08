export function normalizeBase(path: string): string {
  return `/${path.split("/").filter(Boolean).join("/")}`;
}

const env = typeof process === "undefined" ? {} : process.env;

export const SITE_URL = env.SITE_URL || "https://elemental-development-engineering.github.io";
export const BASE_PATH = normalizeBase(env.BASE_PATH ?? "/Slipcase");
export const REPO_URL = "https://github.com/Elemental-Development-Engineering/Slipcase";
export const RELEASE_STATUS = {
  preRelease: true,
  targetVersion: "1.0.0",
  badgeLabel: "v1.0 in preparation",
  note: "Published install commands activate once v1.0.0 is tagged. Pre-release installs use a side-loaded bundle.",
} as const;
export const DOCS_ROOT = "/docs/what-is-slipcase/";

export function withBase(path: string): string {
  if (/^(?:https?:\/\/|\/\/[^/\\]|[#?])/i.test(path)) return path;

  const base = normalizeBase(import.meta.env?.BASE_URL ?? BASE_PATH);
  const suffixStart = path.search(/[?#]/);
  const pathname = suffixStart < 0 ? path : path.slice(0, suffixStart);
  const suffix = suffixStart < 0 ? "" : path.slice(suffixStart);
  const localPath = `/${pathname}`.replace(/\/{2,}/g, "/");

  return `${base === "/" ? "" : base}${localPath}${suffix}`;
}
