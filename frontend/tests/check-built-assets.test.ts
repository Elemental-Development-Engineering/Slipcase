// @vitest-environment node
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";

const script = path.resolve(import.meta.dirname, "../scripts/check-built-assets.mjs");
const dirs: string[] = [];
afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

function run(files: Record<string, string>): { code: number; out: string } {
  const dir = mkdtempSync(path.join(tmpdir(), "assets-"));
  dirs.push(dir);
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
    writeFileSync(path.join(dir, name), text);
  }
  try {
    const out = execFileSync("node", [script, dir], { encoding: "utf8", stdio: "pipe" });
    return { code: 0, out };
  } catch (e) {
    const err = e as { status: number; stderr: string };
    return { code: err.status, out: err.stderr };
  }
}

describe("check-built-assets (security.md section 10)", () => {
  it("passes same-origin assets and allowlisted inert strings", () => {
    const r = run({
      "index.html": '<script type="module" src="/assets/a.js"></script><link rel="stylesheet" href="/assets/a.css">',
      "assets/a.css": "a{background:url(/assets/x.png)} b{background:url(data:image/png;base64,AAAA)}",
      "assets/a.js":
        'const keySignup="https://www.themoviedb.org/settings/api";const m="https://react.dev/errors/1";const ns="http://www.w3.org/2000/svg";const b=new URL(p,"http://localhost");import("./b.js");fetch("/api/v1/x");',
    });
    expect(r.code).toBe(0);
  });

  it.each([
    ["html script src", { "index.html": '<script src="https://cdn.example.com/x.js"></script>' }, "https://cdn.example.com/x.js"],
    ["html link href (protocol-relative)", { "index.html": '<link rel="stylesheet" href="//fonts.example.com/f.css">' }, "//fonts.example.com/f.css"],
    ["css url()", { "a.css": "a{background:url('https://img.example.com/i.png')}" }, "https://img.example.com/i.png"],
    ["css @import", { "a.css": '@import "https://fonts.example.com/f.css";' }, "https://fonts.example.com/f.css"],
    ["js import()", { "a.js": 'import("https://esm.example.com/m.js")' }, "https://esm.example.com/m.js"],
    ["js static import", { "a.js": 'import x from "https://esm.example.com/m.js";' }, "https://esm.example.com/m.js"],
    ["js fetch", { "a.js": 'fetch("https://api.example.com/t")' }, "https://api.example.com/t"],
    ["TMDB signup used as a resource", { "a.js": 'fetch("https://www.themoviedb.org/settings/api")' }, "https://www.themoviedb.org/settings/api"],
    ["another TMDB settings path", { "a.js": 'const u="https://www.themoviedb.org/settings/api/other"' }, "https://www.themoviedb.org/settings/api/other"],
    ["js new URL", { "a.js": 'new URL("https://x.example.com/a")' }, "https://x.example.com/a"],
    ["js embedded script tag", { "a.js": 'd.innerHTML=\'<script src="https://t.example.com/a.js"><\\/script>\'' }, "https://t.example.com/a.js"],
    ["non-allowlisted literal", { "a.js": 'const u="https://tracker.example.com/pixel"' }, "https://tracker.example.com/pixel"],
    ["react.dev outside the errors path is not allowlisted", { "a.js": 'fetch("https://react.dev/errors/1")' }, "https://react.dev/errors/1"],
  ])("fails on %s and names the file and URL", (_name, files, url) => {
    const r = run(files);
    expect(r.code).toBe(1);
    expect(r.out).toContain(url);
    expect(r.out).toContain(Object.keys(files)[0]!);
  });
});
