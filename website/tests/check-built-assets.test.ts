import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { scanBuiltAssets } from "../scripts/check-built-assets.mjs";
import { SITE_URL } from "../src/config/site";

let dist: string;

beforeEach(() => {
  dist = mkdtempSync(join(tmpdir(), "slipcase-assets-"));
});

afterEach(() => {
  rmSync(dist, { recursive: true, force: true });
});

function write(file: string, contents: string) {
  const path = join(dist, file);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, contents);
}

describe("built website assets", () => {
  it("allows external navigation, metadata, self-hosted assets and inert bundle strings", () => {
    write("docs/index.html", `
      <link rel="canonical" href="${SITE_URL}/docs/">
      <meta property="og:image" content="${SITE_URL}/og-card.png">
      <meta name="twitter:image" content="${SITE_URL}/og-card.png">
      <link rel="stylesheet" href="${SITE_URL}/_astro/site.css">
      <script src="/_astro/search.js"></script>
      <a href="https://openlibrary.org/">Open Library</a>
      <img srcset="data:image/gif;base64,AA 1x, /mark.svg 2x">
      <!-- <script src="https://tracking.example/example.js"></script> -->
    `);
    write("_astro/site.css", "@import './tokens.css'; .mark { background: url(data:image/png;base64,AA) }");
    write("_astro/search.mjs", `
      import("./local.mjs");
      const namespace = "http://www.w3.org/2000/svg";
      const url = new URL("/some-path", "https://example.com");
      const example = 'fetch("https://openlibrary.org/")';
      // fetch("https://tracking.example/example.js")
    `);
    write("favicon.svg", '<svg xmlns="http://www.w3.org/2000/svg"><use href="#symbol"/></svg>');
    write("site.webmanifest", '{"icons":[{"src":"/favicon.svg"}],"start_url":"/"}');

    expect(scanBuiltAssets(dist)).toEqual([]);
  });

  it.each([
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css">',
    '<LINK HREF=//example.net/main.css REL="alternate STYLESHEET">',
    '<script src="https://example.net/main.js"></script>',
    '<img src="https://example.net/cover.jpg">',
    '<img srcset="data:image/png;base64,AA 1x, //example.net/cover.jpg 2x">',
    '<picture><source srcset="/cover.png 1x, //example.net/cover.png 2x"></picture>',
    '<video><source src="https://example.net/clip.mp4"></video>',
    '<video poster="//example.net/clip.jpg"></video>',
    '<video src="//example.net/clip.mp4"></video>',
    '<audio src="//example.net/clip.mp3"></audio>',
    '<iframe src="//example.net/player"></iframe>',
    '<noscript><img src="//example.net/pixel"></noscript>',
    '<embed src="//example.net/doc.pdf">',
    '<object data="//example.net/doc.pdf"></object>',
    '<style>.cover{background:url(https://example.net/cover.svg)}</style>',
    '<div style="background:url(https://example.net/cover.svg)"></div>',
    '<script>fetch("https://example.net/pixel")</script>',
    '<svg><image href="https://example.net/sprite.svg"></image></svg>',
    '<svg><rect fill="url(https://example.net/pattern.svg)"></rect></svg>',
  ])("rejects an HTML resource in %s", (markup) => {
    write("docs/index.htm", markup);
    expect(scanBuiltAssets(dist)).toEqual([expect.objectContaining({
      file: join("docs", "index.htm"),
      url: expect.stringMatching(/(?:example\.net|fonts\.googleapis\.com)/),
    })]);
  });

  it.each(["preload", "modulepreload", "prefetch", "icon", "apple-touch-icon", "manifest", "preconnect", "dns-prefetch"])(
    "rejects an external link with rel=%s",
    (rel) => {
      write("index.html", `<link rel="${rel}" href="//cdn.example.net/file">`);
      expect(scanBuiltAssets(dist)).toEqual([{ file: "index.html", url: "//cdn.example.net/file", context: "<link href>" }]);
    },
  );

  it.each([
    ['<a href="javascript:alert(1)">Open</a>', "javascript:alert(1)", "href"],
    ['<a href="jav&#x61;script&colon;alert(1)">Open</a>', "javascript:alert(1)", "href"],
    ['<a href="java&#9;script:alert(1)">Open</a>', "javascript:alert(1)", "href"],
    ['<form action=VbScript:example></form>', "VbScript:example", "action"],
    ['<form action="data:text/html;charset=utf-8,example"></form>', "data:text/html;charset=utf-8,example", "action"],
  ])("rejects unsafe navigation in %s", (markup, url, attribute) => {
    write("index.html", markup);
    expect(scanBuiltAssets(dist)).toEqual([expect.objectContaining({
      file: "index.html",
      url,
      context: expect.stringContaining(attribute),
    })]);
  });

  it.each([
    ["bundle.css", ".font { src: url(https://example.net/font.woff2) }", "https://example.net/font.woff2"],
    ["bundle.css", '@import /* theme */ "//example.net/theme.css";', "//example.net/theme.css"],
    ["bundle.css", String.raw`@\69 mport "//example.net/theme.css";`, "//example.net/theme.css"],
    ["bundle.css", String.raw`.cover { background: url(\68 ttps://example.net/cover.jpg) }`, "https://example.net/cover.jpg"],
    ["bundle.css", String.raw`.cover { background: u\72 l(https://example.net/cover.jpg) }`, "https://example.net/cover.jpg"],
    ["bundle.js", 'fetch(/* endpoint */ "https://example.net/pixel")', "https://example.net/pixel"],
    ["bundle.js", String.raw`fetch("\u0068ttps://example.net/pixel")`, "https://example.net/pixel"],
    ["bundle.mjs", 'import("https://example.net/script.mjs")', "https://example.net/script.mjs"],
    ["bundle.mjs", 'export { run } from "https://example.net/script.mjs"', "https://example.net/script.mjs"],
    ["bundle.cjs", 'importScripts("./local.js", "//example.net/script.js")', "//example.net/script.js"],
    ["bundle.js", 'new WebSocket("wss://example.net/socket")', "wss://example.net/socket"],
    ["bundle.js", 'new EventSource("//example.net/events")', "//example.net/events"],
    ["bundle.js", 'new Worker(new URL("./worker.js", "https://example.net/"))', "https://example.net/worker.js"],
    ["bundle.js", 'new SharedWorker("https://example.net/worker.js")', "https://example.net/worker.js"],
    ["bundle.js", 'navigator.sendBeacon("https://example.net/beacon")', "https://example.net/beacon"],
    ["bundle.js", 'fetch("http://www.w3.org/2000/svg")', "http://www.w3.org/2000/svg"],
    ["bundle.js", 'fetch("https://" + "example.net/pixel")', "https://example.net/pixel"],
    ["bundle.js", 'fetch(`https://example.net/${path}`)', "https://example.net/"],
    ["bundle.js", `const markup = '<script src="//example.net/embedded.js"></script>'`, "//example.net/embedded.js"],
    ["bundle.js", `const markup = '<link rel="stylesheet" href="//example.net/embedded.css">'`, "//example.net/embedded.css"],
    ["bundle.js", 'const markup = `<script nonce="${nonce}" src="//example.net/embedded.js"></script>`', "//example.net/embedded.js"],
    ["icon.svg", '<svg><image href="//example.net/image.svg"/></svg>', "//example.net/image.svg"],
    ["site.webmanifest", '{"icons":[{"src":"https://example.net/icon.png"}]}', "https://example.net/icon.png"],
  ])("checks resources in %s (%s)", (file, contents, url) => {
    const name = join("bundles", file);
    write(name, contents);
    expect(scanBuiltAssets(dist)).toEqual([expect.objectContaining({ file: name, url })]);
  });
});
