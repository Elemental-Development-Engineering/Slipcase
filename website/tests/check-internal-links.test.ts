import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { checkInternalLinks } from "../scripts/check-internal-links.mjs";

let dist: string;

beforeEach(() => {
  dist = mkdtempSync(join(tmpdir(), "slipcase-links-"));
});

afterEach(() => {
  rmSync(dist, { recursive: true, force: true });
});

function write(file: string, contents = "") {
  const path = join(dist, file);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, contents);
}

describe("built website links", () => {
  it.each([["/Slipcase", "/Slipcase"], ["//Slipcase///", "/Slipcase"], ["/", ""]])(
    "resolves files and fragments at the %s base",
    (base, prefix) => {
      write("index.html", `
        <h1 id="intro&amp;setup">Intro</h1>
        <a href="${prefix}/docs/install/#setup">Install</a>
        <a href="${prefix}/faq?search=value#About%20Slipcase">FAQ</a>
        <a href="${prefix || "/"}">Home</a>
        <link rel="icon" href="${prefix}/favicon.svg">
      `);
      write("docs/install/index.html", `
        <h2 id=setup>Setup</h2>
        <a href="#setup">This section</a>
        <a href="?details=1#setup">Setup with details</a>
        <a href="../deployment/#r%C3%A9store">Restore</a>
        <a href="../../#intro%26setup">Intro</a>
        <img src="../../cover%20image.png" srcset="data:image/gif;base64,AA 1x, ${prefix}/cover%20image.png 2x">
      `);
      write("docs/deployment/index.html", '<h2 id="réstore">Restore</h2>');
      write("faq.html", '<h1 id="About Slipcase">About Slipcase</h1>');
      write("favicon.svg");
      write("cover image.png");

      expect(checkInternalLinks(dist, base)).toEqual([]);
    },
  );

  it("ignores external URLs and does not interpret examples as markup", () => {
    write("index.html", `
      <link rel="canonical" href="https://example.net/Slipcase/">
      <a href="http://example.net/">HTTP</a>
      <a href="//example.net/">Protocol relative</a>
      <a href="mailto:someone@example.net">Email</a>
      <a href="tel:1234">Call</a>
      <img src="data:image/gif;base64,AA">
      <img src="blob:https://example.net/id">
      <!-- <a href="/missing">Comment</a> -->
      <script>const example = '<a href="/missing">Example</a>';</script>
      <pre>&lt;a href="/missing"&gt;Example&lt;/a&gt;</pre>
    `);
    expect(checkInternalLinks(dist, "/Slipcase")).toEqual([]);
  });

  it("finds missing pages and missing asset candidates in nested pages", () => {
    write("docs/install/index.html", `
      <a href="../missing/">Missing</a>
      <img src="/Slipcase/cover.png" srcset="/Slipcase/cover.png 1x, /Slipcase/cover-2x.png 2x">
    `);
    write("cover.png");
    expect(checkInternalLinks(dist, "/Slipcase")).toEqual([
      { file: "docs/install/index.html", url: "../missing/", reason: "target file does not exist" },
      { file: "docs/install/index.html", url: "/Slipcase/cover-2x.png", reason: "target file does not exist" },
    ]);
  });

  it("finds missing case-sensitive fragments on both the current page and another page", () => {
    write("index.html", '<a href="#Present">Self</a> <a href="docs/#missing">Docs</a><h2 id="present">Present</h2>');
    write("docs/index.html", '<template><h2 id="missing">Example</h2></template>');
    expect(checkInternalLinks(dist, "/")).toEqual([
      { file: "index.html", url: "#Present", reason: "fragment #Present does not exist in index.html" },
      { file: "index.html", url: "docs/#missing", reason: "fragment #missing does not exist in docs/index.html" },
    ]);
  });

  it("requires the configured path prefix, including its segment boundary", () => {
    write("index.html", '<a href="/docs/">Docs</a><a href="/SlipcaseExtra/docs/">Extra</a><img src=/favicon.svg>');
    write("docs/index.html");
    write("favicon.svg");
    expect(checkInternalLinks(dist, "/Slipcase")).toEqual(
      ["/docs/", "/SlipcaseExtra/docs/", "/favicon.svg"].map((url) => ({
        file: "index.html", url, reason: "URL is outside the configured base path /Slipcase",
      })),
    );
  });

  it("rejects a relative path that escapes the base even when its target exists in dist", () => {
    write("index.html", '<a href="../docs/">Docs</a>');
    write("docs/index.html");
    expect(checkInternalLinks(dist, "/Slipcase")).toEqual([
      { file: "index.html", url: "../docs/", reason: "URL is outside the configured base path /Slipcase" },
    ]);
  });
});
