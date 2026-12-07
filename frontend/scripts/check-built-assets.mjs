#!/usr/bin/env node
// security.md section 10 (M1): "No third-party URLs appear in the built assets."
// Usage: node scripts/check-built-assets.mjs [dist-dir]   (default: dist)
//
// Two tiers:
//  1. Resource contexts (strict, no allowlist): anything the browser would load or navigate to
//     automatically - src/href/srcset/poster in HTML, url()/@import in CSS, import/import()/from,
//     fetch(), new URL(), new Request/Worker/EventSource/WebSocket, importScripts, and
//     <script>/<link> markup embedded in JS strings. An absolute or protocol-relative URL here fails.
//  2. Any other absolute URL literal (http, https, ws, wss, //host): fails unless it matches the
//     allowlist of inert strings that ship inside bundled library messages / namespace constants.
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/** Inert strings (error-message links, XML namespaces, URL-parsing base) - never fetched. */
export const ALLOWLIST = [
  /^https?:\/\/(www\.)?w3\.org\//i,
  /^https:\/\/react\.dev\/errors/i,
  /^https:\/\/reactrouter\.com\//i,
  /^https:\/\/tailwindcss\.com(\/|$)/i,
  /^http:\/\/localhost$/i, // base argument for `new URL(path, base)`
  /^https:\/\/catalog\.example\.lan$/i, // placeholder text in form inputs
  // Outbound attribution links on the About page (user-clicked anchors, never loaded by the page).
  /^https:\/\/www\.themoviedb\.org\/$/i,
  /^https:\/\/openlibrary\.org\/$/i,
  /^https:\/\/www\.themoviedb\.org\/settings\/api$/i, // user-clicked key registration link
  // Provider terms pages (same: user-clicked anchors on the About page).
  /^https:\/\/www\.themoviedb\.org\/api-terms-of-use$/i,
  /^https:\/\/openlibrary\.org\/developers\/api$/i,
  // zxing-wasm's default locateFile prefix. Dead code: src/lib/scanner/zxing-decoder.ts overrides
  // locateFile to return the self-hosted wasm and never uses the prefix (ADR-0012).
  /^https:\/\/fastly\.jsdelivr\.net\/npm\/zxing-wasm@[\d.]+\/dist\/\$?$/i, // the template literal is `.../dist/${file}`
];

const ABSOLUTE = /^\/\/|^[a-z][a-z0-9+.-]*:\/\/|^(?:https?|wss?|ftp):/i;
const isThirdParty = (u) => {
  const t = u.trim();
  // Bare `http://localhost` is only ever the base argument of `new URL(path, base)` (React Router, our client).
  if (/^http:\/\/localhost\/?$/i.test(t)) return false;
  if (/^(?:data|blob|about|javascript|mailto|tel):/i.test(t)) return false;
  return ABSOLUTE.test(t);
};

const URL_LITERAL = /(?:https?|wss?):\/\/[^\s"'`<>)\\,;{}]+|(?<=["'`(=])\/\/[a-z0-9-]+(?:\.[a-z0-9-]+)+[^\s"'`<>)\\,;{}]*/gi;

const HTML_ATTR = /\b(?:src|href|srcset|poster|action|data|formaction|manifest)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>"']+))/gi;
const CSS_URL = /url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s]*))\s*\)/gi;
const CSS_IMPORT = /@import\s+(?:url\(\s*)?(?:"([^"]*)"|'([^']*)')/gi;
const JS_CALLS = [
  /\bimport\s*\(\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)/g,
  /\bfetch\s*\(\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)/g,
  /\bnew\s+(?:URL|Request|Worker|SharedWorker|EventSource|WebSocket)\s*\(\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)/g,
  /\bimportScripts\s*\(\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)/g,
  /\b(?:import|export)\s*(?:[\w*{}\s,$]*?\bfrom\s*)?(?:"([^"]*)"|'([^']*)')/g,
  /\.(?:src|href|action)\s*=\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)/g,
  /\bsetAttribute\s*\(\s*["'](?:src|href)["']\s*,\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)/g,
];

function* matches(re, text) {
  for (const m of text.matchAll(re)) {
    const url = m.slice(1).find((g) => g !== undefined);
    if (url !== undefined) yield url;
  }
}

function walk(dir) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const p = path.join(dir, name);
    if (statSync(p).isDirectory()) out.push(...walk(p));
    else out.push(p);
  }
  return out;
}

/** @returns {{file: string, url: string, context: string}[]} */
export function scanDir(dir) {
  const findings = [];
  for (const file of walk(dir)) {
    const ext = path.extname(file).toLowerCase();
    const isHtml = ext === ".html" || ext === ".htm";
    const isCss = ext === ".css";
    const isJs = [".js", ".mjs", ".cjs"].includes(ext);
    const isText = isHtml || isCss || isJs || [".svg", ".json", ".webmanifest", ".xml"].includes(ext);
    if (!isText) continue;
    const text = readFileSync(file, "utf8");
    const rel = path.relative(dir, file);
    const resource = new Set();
    const flag = (url, context) => {
      if (isThirdParty(url)) {
        findings.push({ file: rel, url: url.trim(), context });
        resource.add(url.trim());
      }
    };
    if (isHtml || isJs || ext === ".svg") for (const u of matches(HTML_ATTR, text)) flag(u, "html src/href attribute");
    if (isCss || isHtml || isJs || ext === ".svg") {
      for (const u of matches(CSS_URL, text)) flag(u, "css url()");
      for (const u of matches(CSS_IMPORT, text)) flag(u, "css @import");
    }
    if (isJs) for (const re of JS_CALLS) for (const u of matches(re, text)) flag(u, "js resource call");
    // Tier 2: every other absolute URL literal must be allowlisted.
    for (const m of text.matchAll(URL_LITERAL)) {
      const url = m[0];
      if (resource.has(url) || [...resource].some((r) => url.startsWith(r))) continue;
      if (ALLOWLIST.some((a) => a.test(url))) continue;
      findings.push({ file: rel, url, context: "url literal (not allowlisted)" });
    }
  }
  return findings;
}

const invoked = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (invoked) {
  const dir = path.resolve(process.argv[2] ?? "dist");
  let found;
  try {
    found = scanDir(dir);
  } catch (e) {
    console.error(`check-built-assets: cannot scan ${dir}: ${e.message}. Run "pnpm build" first.`);
    process.exit(2);
  }
  if (found.length) {
    console.error(`check-built-assets: ${found.length} third-party URL(s) in ${dir}:`);
    for (const f of found) console.error(`  ${f.file}: ${f.url}  [${f.context}]`);
    process.exit(1);
  }
  console.log(`check-built-assets: OK, no third-party URLs in ${dir}`);
}
