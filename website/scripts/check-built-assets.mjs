import { readFileSync } from "node:fs";
import { extname, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { ident, parse, tokenize, tokenTypes, walk } from "css-tree";
import ts from "typescript";
import { SITE_URL } from "../src/config/site.ts";
import { builtFiles, markupElements, normalizeUrl, srcsetUrls } from "./built-site.mjs";

const resourceAttrs = {
  audio: ["src"],
  base: ["href"],
  embed: ["src"],
  feimage: ["href", "xlink:href"],
  iframe: ["src"],
  image: ["href", "xlink:href"],
  img: ["src", "srcset"],
  input: ["src"],
  object: ["data"],
  script: ["src", "href", "xlink:href"],
  source: ["src", "srcset"],
  track: ["src"],
  use: ["href", "xlink:href"],
  video: ["src", "poster"],
};
const resourceRels = new Set([
  "stylesheet", "preload", "modulepreload", "prefetch", "icon", "apple-touch-icon",
  "manifest", "preconnect", "dns-prefetch",
]);
const jsExtensions = new Set([".js", ".mjs", ".cjs"]);
const markupExtensions = new Set([".html", ".htm", ".svg"]);
const unsafeScheme = /^(?:(?:java|vb)script:|data:\s*text\/html(?:[\s;,]|$))/i;
const fetchCalls = new Set(["fetch", "import", "importScripts", "sendBeacon"]);
const resourceConstructors = new Set(["WebSocket", "EventSource", "Worker", "SharedWorker"]);
const svgPaintAttrs = ["clip-path", "cursor", "fill", "filter", "marker-end", "marker-mid", "marker-start", "mask", "stroke"];

/** @typedef {(url: string, context: string) => void} Report */

/** @param {string} css @param {Report} resource */
function scanCss(css, resource, context = "stylesheet") {
  // CSS permits an escaped function name. Canonicalize it before css-tree
  // parses an unquoted URL, so it receives the same treatment as plain url().
  if (css.includes("\\")) {
    const parts = [];
    let cursor = 0;
    tokenize(css, (type, start, end) => {
      if (type !== tokenTypes.Function) return;
      const name = css.slice(start, end - 1);
      if (name.includes("\\") && ident.decode(name).toLowerCase() === "url") {
        parts.push(css.slice(cursor, start), "url(");
        cursor = end;
      }
    });
    if (parts.length) css = parts.join("") + css.slice(cursor);
  }
  walk(parse(css, { context, parseCustomProperty: true }), (node) => {
    if (node.type === "Url") resource(node.value, "CSS url()");
    if (node.type === "Atrule" && ident.decode(node.name).toLowerCase() === "import") {
      const target = node.prelude?.children.first;
      if (target?.type === "String") resource(target.value, "CSS @import");
    }
    if (node.type === "Function") {
      const name = ident.decode(node.name).toLowerCase();
      if (/^(?:-webkit-)?image-set$/.test(name)) {
        for (const child of node.children) {
          if (child.type === "String") resource(child.value, `CSS ${name}()`);
        }
      }
    }
  });
}

/** @param {ReturnType<typeof markupElements> extends IterableIterator<infer E> ? E : never} element */
function* markupResources({ tag, attrs }) {
  let names = Object.hasOwn(resourceAttrs, tag) ? resourceAttrs[tag] : [];
  if (tag === "link" && attrs.get("rel")?.toLowerCase().split(/[\t\n\f\r ]+/).some((rel) => resourceRels.has(rel))) {
    names = ["href", "imagesrcset"];
  }
  for (const name of names) {
    const value = attrs.get(name);
    if (value === undefined) continue;
    for (const url of name.endsWith("srcset") ? srcsetUrls(value) : [value]) yield [url, `<${tag} ${name}>`];
  }
}

/** @param {ts.Expression | undefined} expression */
function expressionName(expression) {
  if (!expression) return undefined;
  if (ts.isIdentifier(expression)) return expression.text;
  if (ts.isPropertyAccessExpression(expression)) return expression.name.text;
  if (ts.isElementAccessExpression(expression) && ts.isStringLiteralLike(expression.argumentExpression)) {
    return expression.argumentExpression.text;
  }
  if (expression.kind === ts.SyntaxKind.ImportKeyword) return "import";
}

/**
 * Read a literal prefix even if its trailing path is computed at runtime.
 * @param {ts.Expression | undefined} expression
 * @returns {{text: string, complete: boolean}}
 */
function stringPrefix(expression) {
  if (expression && ts.isStringLiteralLike(expression)) return { text: expression.text, complete: true };
  if (expression && ts.isParenthesizedExpression(expression)) return stringPrefix(expression.expression);
  if (expression && ts.isTemplateExpression(expression)) {
    let text = expression.head.text;
    for (const span of expression.templateSpans) {
      const part = stringPrefix(span.expression);
      text += part.text;
      if (!part.complete) return { text, complete: false };
      text += span.literal.text;
    }
    return { text, complete: true };
  }
  if (expression && ts.isBinaryExpression(expression) && expression.operatorToken.kind === ts.SyntaxKind.PlusToken) {
    const left = stringPrefix(expression.left);
    if (!left.complete) return left;
    const right = stringPrefix(expression.right);
    return { text: left.text + right.text, complete: right.complete };
  }
  return { text: "", complete: false };
}

/** @param {ts.Expression | undefined} expression @returns {string} */
function resourceArgument(expression) {
  if (expression && ts.isNewExpression(expression)) {
    const name = expressionName(expression.expression);
    const [target, base] = expression.arguments ?? [];
    if (name === "Request") return resourceArgument(target);
    if (name === "URL") {
      const url = stringPrefix(target).text;
      const baseUrl = stringPrefix(base).text;
      return URL.canParse(url, baseUrl) ? new URL(url, baseUrl).href : url;
    }
  }
  return stringPrefix(expression).text;
}

/** @param {string} js @param {Report} resource */
function scanJs(js, resource) {
  const source = ts.createSourceFile("built.js", js, ts.ScriptTarget.Latest, false, ts.ScriptKind.JS);

  /** @param {ts.Node} node */
  function visit(node) {
    if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier) {
      resource(resourceArgument(node.moduleSpecifier), "JS module dependency");
    } else if (ts.isCallExpression(node) || ts.isNewExpression(node)) {
      const name = expressionName(node.expression);
      const names = ts.isCallExpression(node) ? fetchCalls : resourceConstructors;
      if (names.has(name)) {
        const args = node.arguments ?? [];
        for (const arg of name === "importScripts" ? args : args.slice(0, 1)) {
          resource(resourceArgument(arg), `JS ${name}()`);
        }
      }
    }

    // Inspect executable resource contexts and embedded tags. Standalone URL
    // strings (SVG namespaces, Pagefind credits and URL-parsing bases) are inert.
    let text = ts.isStringLiteralLike(node) ? node.text : "";
    if (ts.isTemplateExpression(node)) {
      text = node.head.text;
      for (const { expression, literal } of node.templateSpans) {
        const part = stringPrefix(expression);
        text += (part.complete ? part.text : "dynamic") + literal.text;
      }
    }
    if (/<(?:script|link)(?=[\s/>])/i.test(text)) {
      for (const element of markupElements(text)) {
        if (element.tag === "script" || element.tag === "link") {
          for (const [url, context] of markupResources(element)) resource(url, `JS embedded ${context}`);
        }
      }
    }
    ts.forEachChild(node, visit);
  }

  visit(source);
}

/** @param {string} markup @param {Report} resource @param {Report} report */
function scanMarkup(markup, resource, report) {
  for (const element of markupElements(markup)) {
    const { tag, attrs, text, namespace } = element;
    for (const name of ["href", "xlink:href", "action", "formaction"]) {
      const url = normalizeUrl(attrs.get(name) ?? "");
      if (unsafeScheme.test(url)) report(url, `unsafe scheme in <${tag} ${name}>`);
    }
    for (const [url, context] of markupResources(element)) resource(url, context);
    if (tag === "style") scanCss(text, resource);
    if (attrs.has("style")) scanCss(attrs.get("style"), resource, "declarationList");
    if (namespace === "http://www.w3.org/2000/svg") {
      for (const name of svgPaintAttrs) {
        const value = attrs.get(name);
        if (value?.includes("(")) scanCss(value, resource, "value");
      }
    }
    if (tag === "script" && !attrs.has("src")) {
      const type = attrs.get("type")?.trim().toLowerCase() ?? "";
      if (!type || type === "module" || /^(?:text|application)\/(?:x-)?(?:java|ecma)script\b/.test(type)) {
        scanJs(text, resource);
      }
    }
    if (tag === "iframe" && attrs.has("srcdoc")) scanMarkup(attrs.get("srcdoc"), resource, report);
  }
}

/** @param {string} json @param {Report} resource */
function scanManifest(json, resource) {
  const manifest = JSON.parse(json);
  const lists = [manifest.icons, manifest.screenshots, ...(manifest.shortcuts ?? []).map((shortcut) => shortcut.icons)];
  for (const images of lists) {
    for (const image of images ?? []) {
      if (typeof image.src === "string") resource(image.src, "web manifest image");
    }
  }
}

/** @param {string} distDir @returns {{file: string, url: string, context: string}[]} */
export function scanBuiltAssets(distDir) {
  const site = new URL(SITE_URL);
  const findings = [];
  for (const file of builtFiles(distDir)) {
    const ext = extname(file).toLowerCase();
    if (!markupExtensions.has(ext) && !jsExtensions.has(ext) && ext !== ".css" && ext !== ".webmanifest") continue;
    const contents = readFileSync(file, "utf8");
    const report = (url, context) => findings.push({ file: relative(distDir, file), url, context });
    const resource = (value, context) => {
      const url = normalizeUrl(value);
      const target = URL.parse(url, site);
      const network = /^(?:https?|wss?|ftp):$/.test(target?.protocol ?? "");
      if (network && target.origin !== site.origin) report(url, context);
    };

    if (markupExtensions.has(ext)) scanMarkup(contents, resource, report);
    if (ext === ".css") scanCss(contents, resource);
    if (jsExtensions.has(ext)) scanJs(contents, resource);
    if (ext === ".webmanifest") scanManifest(contents, resource);
  }
  return findings;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const distDir = resolve(process.argv[2] ?? "dist");
  try {
    const findings = scanBuiltAssets(distDir);
    if (findings.length) {
      for (const { file, url, context } of findings) console.error(`  ${file}: ${url} [${context}]`);
      console.error(`check-built-assets: ${findings.length} third-party resource or unsafe URL(s).`);
      process.exitCode = 1;
    } else {
      console.log("check-built-assets: 0 third-party resource loads, 0 unsafe URLs.");
    }
  } catch (error) {
    console.error(`check-built-assets: cannot scan ${distDir}: ${error.message}`);
    process.exitCode = 2;
  }
}
