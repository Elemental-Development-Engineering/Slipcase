import { readFileSync } from "node:fs";
import { extname, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { normalizeBase } from "../src/config/site.ts";
import { builtFiles, markupElements, normalizeUrl, srcsetUrls } from "./built-site.mjs";

const verificationOrigin = "https://slipcase.invalid";
const external = /^(?:\/\/|(?:https?|mailto|tel|data|blob):)/i;
const htmlFile = /\.html?$/i;

/** @param {string} value */
function decodePath(value) {
  return value.split("/").map((part) => {
    const decoded = decodeURIComponent(part);
    if (/[\/\\\0]/.test(decoded)) throw new Error("encoded path separator");
    return decoded;
  }).join("/");
}

/** @param {string} distDir @param {string} basePath @returns {{file: string, url: string, reason: string}[]} */
export function checkInternalLinks(distDir, basePath) {
  const base = normalizeBase(basePath);
  const prefix = base === "/" ? "" : base;
  const files = new Map(
    [...builtFiles(distDir)].map((file) => [relative(distDir, file).split(sep).join("/"), file]),
  );
  const pages = new Map();
  const findings = [];

  /** @param {string} file */
  function page(file) {
    if (!pages.has(file)) {
      const ids = new Set();
      const links = new Set();
      for (const { attrs, inTemplate } of markupElements(readFileSync(files.get(file), "utf8"))) {
        if (!inTemplate && attrs.has("id")) ids.add(attrs.get("id"));
        for (const name of ["href", "src"]) {
          if (attrs.has(name)) links.add(attrs.get(name));
        }
        for (const url of srcsetUrls(attrs.get("srcset") ?? "")) links.add(url);
      }
      pages.set(file, { ids, links });
    }
    return pages.get(file);
  }

  /** @param {string} path */
  const atBase = (path) => !prefix || path === prefix || path.startsWith(`${prefix}/`);

  for (const file of files.keys()) {
    if (extname(file).toLowerCase() !== ".html") continue;
    const route = file.split("/").map(encodeURIComponent).join("/").replace(/(^|\/)index\.html$/, "$1");
    const current = `${verificationOrigin}${prefix}/${route}`;

    for (const link of page(file).links) {
      const url = normalizeUrl(link);
      const report = (reason) => findings.push({ file, url, reason });
      const webPath = url.replace(/\\/g, "/");
      if (external.test(webPath)) continue;

      const targetUrl = URL.parse(url, current);
      if (!targetUrl || targetUrl.origin !== verificationOrigin) {
        report("invalid internal URL");
        continue;
      }
      if ((webPath.startsWith("/") && !atBase(webPath.split(/[?#]/, 1)[0])) || !atBase(targetUrl.pathname)) {
        report(`URL is outside the configured base path ${base}`);
        continue;
      }

      let path;
      let fragment;
      try {
        path = decodePath(targetUrl.pathname.slice(prefix.length)).replace(/^\/|\/$/g, "");
        fragment = decodeURIComponent(targetUrl.hash.slice(1));
      } catch {
        report("invalid percent encoding or encoded path separator");
        continue;
      }

      const candidates = path ? [path, `${path}/index.html`, `${path}.html`] : ["index.html"];
      const target = candidates.find((candidate) => files.has(candidate));
      if (!target) {
        report("target file does not exist");
      } else if (fragment && htmlFile.test(target) && !page(target).ids.has(fragment)) {
        report(`fragment #${fragment} does not exist in ${target}`);
      }
    }
  }
  return findings;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const distDir = resolve(process.argv[2] ?? "dist");
  try {
    const findings = checkInternalLinks(distDir, process.env.BASE_PATH ?? "/Slipcase");
    if (findings.length) {
      for (const { file, url, reason } of findings) console.error(`  ${file}: ${url} [${reason}]`);
      console.error(`check-internal-links: ${findings.length} broken internal link(s).`);
      process.exitCode = 1;
    } else {
      console.log("check-internal-links: 0 broken internal links.");
    }
  } catch (error) {
    console.error(`check-internal-links: cannot scan ${distDir}: ${error.message}`);
    process.exitCode = 2;
  }
}
