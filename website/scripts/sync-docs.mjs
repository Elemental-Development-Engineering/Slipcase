import { mkdirSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname, posix, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
const repoUrl = "https://github.com/Elemental-Development-Engineering/Slipcase";
const syncedSlug = "docs/synced";
const contentDir = "website/src/content/docs";

const documents = [
  ["docs/install.md", "install.md", "Install Slipcase",
    "One command, one setup link: install Slipcase on Linux or macOS with Docker Compose and the optional Rust host CLI."],
  ["docs/deployment.md", "deployment.md", "Deployment & Operations",
    "Configure networking, phones, agent access, upgrades, and backups for a self-hosted Slipcase instance."],
  ["docs/guides/garage-agent-hermes.md", "homelab-reference.md", "Reference Homelab Install",
    "Follow the maintainer’s home server setup with Tailscale, a same-host agent, and NAS backups."],
  ["docs/resilience.md", "resilience.md", "Resilience & Failure Modes",
    "See how Slipcase protects the catalog when a provider, disk, database, or app process fails."],
  ["docs/performance.md", "performance.md", "Performance Benchmarks",
    "Review measured search, scanning, job queue, concurrency, and idle memory performance."],
  ["docs/concurrency.md", "concurrency.md", "Concurrency & SQLite WAL",
    "Understand request threads, SQLite write locking, and how Slipcase handles a busy database."],
  ["docs/agent-guide.md", "agent-guide.md", "Agent Guide (REST & MCP)",
    "Connect an agent and learn the tools, permissions, and review rules for working with the catalog."],
  ["clients/slipcasectl/README.md", "slipcasectl.md", "slipcasectl CLI",
    "Use the command-line client to query the catalog, submit changes, or run the stdio MCP bridge."],
  ["clients/agent-skill/slipcase/SKILL.md", "agent-skill.md", "Runtime Agent Skill",
    "Give an agent the catalog workflows for finding media, recording activity, and proposing changes."],
  ["docs/agent-sample-tasks.md", "agent-sample-tasks.md", "Agent Sample Tasks",
    "Follow worked examples of catalog searches, reading and viewing history, and reviewable writes."],
  ["docs/domain-model.md", "domain-model.md", "Domain Model",
    "Explore the catalog’s data model, including Works, Releases, Holdings, activity, and identifiers."],
  ["docs/security.md", "security.md", "Security Model",
    "Review the threat model, account and agent permissions, outbound requests, secrets, and audit trail."],
  ["SECURITY.md", "security-policy.md", "Security Policy",
    "Learn how to report a Slipcase vulnerability privately and which versions receive security fixes."],
  ["CHANGELOG.md", "changelog.md", "Changelog",
    "See what changed in each Slipcase release."],
  ["CONTRIBUTING.md", "contributing.md", "Contributing",
    "Find the project’s development workflow, contribution rules, and release conventions."],
];

const preReleaseNote = ":::note[v1.0 in preparation]\n"
  + "Published image and installer URLs activate once `v1.0.0` is tagged. For pre-release testing, use an offline side-loaded bundle.\n"
  + ":::";

// Recognize HTML element names without treating placeholders such as <path> as markup.
const htmlElements = new Set(`
  a abbr address area article aside audio b base bdi bdo blockquote body br button canvas caption
  cite code col colgroup data datalist dd del details dfn dialog div dl dt em embed fieldset
  figcaption figure footer form h1 h2 h3 h4 h5 h6 head header hgroup hr html i iframe img input ins
  kbd label legend li link main map mark menu meta meter nav noscript object ol optgroup option
  output p picture pre progress q rp rt ruby s samp script search section select slot small source
  span strong style sub summary sup table tbody td template textarea tfoot th thead time title tr
  track u ul var video wbr
`.trim().split(/\s+/));

/** @typedef {{source: string, output: string, title?: string, description?: string}} Document */
/**
 * @typedef {object} LinkContext
 * @property {string} source Repository-relative source file.
 * @property {ReadonlyMap<string, string>} routes Starlight slugs by repository-relative source file.
 * @property {(path: string) => boolean} [isDirectory] Repository directory lookup.
 */

/** @param {string} config */
export function parsePreRelease(config) {
  const flag = config.match(/\bpreRelease:\s*(true|false)\b/);
  if (!flag) throw new Error("Expected a boolean preRelease in website/src/config/site.ts");
  return flag[1] === "true";
}

/** @param {string} markdown */
export function stripFrontmatter(markdown) {
  return markdown
    .replace(/^\uFEFF/, "")
    .replace(/^---[ \t]*\r?\n(?:[^\n]*\n)*?(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/, "");
}

/** @param {string} markdown */
export function stripLeadingHeading(markdown) {
  const heading = markdown.match(/^(?:[ \t]*\r?\n)* {0,3}#[ \t]+([^\r\n]+)(?:\r?\n|$)/);
  if (!heading) return { title: undefined, body: markdown };
  return {
    title: heading[1].replace(/[ \t]+#+[ \t]*$/, "").trim(),
    body: markdown.slice(heading[0].length).replace(/^(?:[ \t]*\r?\n)+/, ""),
  };
}

/** @param {string} path */
function encodeRepoPath(path) {
  return path.split("/").map(encodeURIComponent).join("/").replace(/\(/g, "%28").replace(/\)/g, "%29");
}

/** @param {string} target @param {LinkContext} context */
export function rewriteLinkTarget(target, { source, routes, isDirectory }) {
  if (!target || /^(?:[a-z][a-z\d+.-]*:|\/\/|[#?])/i.test(target)) return target;

  const [, pathname, suffix] = target.match(/^([^?#]*)(.*)$/s);
  let decodedPath = pathname.replace(/\\([()])/g, "$1");
  try {
    decodedPath = decodeURIComponent(decodedPath);
  } catch {
    // A repository filename can contain a literal percent sign.
  }
  const repoPath = posix.normalize(
    decodedPath.startsWith("/") ? decodedPath.slice(1) : posix.join(posix.dirname(source), decodedPath),
  ).replace(/\/$/, "");
  if (repoPath === ".." || repoPath.startsWith("../")) return target;

  const targetRoute = routes.get(repoPath);
  if (targetRoute) {
    const relative = posix.relative(routes.get(source), targetRoute);
    return relative ? relative + "/" + suffix : "./" + suffix;
  }

  const kind = pathname.endsWith("/") || isDirectory?.(repoPath) ? "tree" : "blob";
  const path = repoPath === "." ? "" : `/${encodeRepoPath(repoPath)}`;
  return `${repoUrl}/${kind}/master${path}${suffix}`;
}

// Destinations can be angle-delimited or include escaped or balanced parentheses.
const destination = /^(?:<([^<>\r\n]*)>|((?:\\[^\s]|[^\s()<>\\]|\((?:\\[^\s]|[^\s()<>\\])*\))+))/;
const linkEnd = /^(?:[ \t\r\n]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^()\r\n]*\)))?[ \t\r\n]*\)/;

/** @param {string} value */
function escapePlaceholderTag(value) {
  if (/^<!--|^<!doctype\b/i.test(value)) return value;
  if (/^<(?:[a-z][a-z\d+.-]*:|\/\/)[^<>\s]+>$/i.test(value)) return value;
  if (/^<[^<>\s@]+@[^<>\s@]+>$/u.test(value)) return value;
  const element = value.match(/^<\/?([a-z][a-z\d-]*)(?=[\t />])/i);
  if (element && htmlElements.has(element[1].toLowerCase())) return value;
  return `\\<${value.slice(1, -1)}\\>`;
}

/** @param {string} prose @param {LinkContext} context */
function rewriteProse(prose, context) {
  const tokens = /\\[^\r\n]|(?<code>`+)|(?<reference>^ {0,3}\[(?:\\.|[^\]\\\r\n])+\]:[ \t]*)|(?<link>\]\()|\[|\]|(?<tag><!--[\s\S]*?-->|<(?:(?:"[^"\r\n]*"|'[^'\r\n]*')|[^<>\r\n])+?>)|(?<blank>\r?\n[ \t]*\r?\n)/gm;
  const output = [];
  let cursor = 0;
  let brackets = 0;

  for (const token of prose.matchAll(tokens)) {
    if (token.index < cursor) continue;
    const [value] = token;
    const { code, reference, link, tag, blank } = token.groups;
    const end = token.index + value.length;

    if (code) {
      // A code span closes only at another run of exactly the same width, in the same paragraph.
      const closing = new RegExp("(?<!\x60)" + code + "(?!\x60)|\\r?\\n[ \\t]*\\r?\\n", "g");
      closing.lastIndex = end;
      const match = closing.exec(prose);
      if (match?.[0] === code) {
        output.push(prose.slice(cursor, closing.lastIndex));
        cursor = closing.lastIndex;
      }
    } else if (reference || (link && brackets > 0)) {
      if (link) brackets -= 1;
      const whitespace = prose.slice(end).match(/^[ \t]*(?:\r?\n[ \t]*)?/)[0];
      const start = end + whitespace.length;
      const target = destination.exec(prose.slice(start));
      if (!target) continue;
      const targetEnd = start + target[0].length;
      const ending = link ? linkEnd.exec(prose.slice(targetEnd)) : null;
      if (link && !ending) continue;

      const [, angleTarget, bareTarget] = target;
      const rewritten = rewriteLinkTarget(angleTarget ?? bareTarget, context);
      output.push(prose.slice(cursor, start), angleTarget === undefined ? rewritten : `<${rewritten}>`);
      cursor = targetEnd + (ending?.[0].length ?? 0);
      output.push(prose.slice(targetEnd, cursor));
    } else if (tag) {
      output.push(prose.slice(cursor, token.index), escapePlaceholderTag(tag));
      cursor = end;
    } else if (value === "[") {
      brackets += 1;
    } else if (value === "]") {
      brackets = Math.max(0, brackets - 1);
    } else if (blank) {
      brackets = 0;
    }
  }
  output.push(prose.slice(cursor));
  return output.join("");
}

/** @param {string} markdown @param {LinkContext} context */
export function rewriteMarkdown(markdown, context) {
  const output = [];
  let prose = [];
  let openFence;
  for (const line of markdown.match(/[^\n]*\n|[^\n]+$/g) ?? []) {
    const fence = line.match(/^(?:[ \t]*>[ \t]?)*[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)?(`{3,}|~{3,})([^\r\n]*)/);
    if (openFence) {
      output.push(line);
      if (fence && fence[1][0] === openFence[0] && fence[1].length >= openFence.length && !fence[2].trim()) {
        openFence = undefined;
      }
    } else if (fence && (fence[1][0] === "~" || !fence[2].includes("`"))) {
      output.push(rewriteProse(prose.join(""), context), line);
      prose = [];
      openFence = fence[1];
    } else {
      prose.push(line);
    }
  }
  output.push(rewriteProse(prose.join(""), context));
  return output.join("");
}

/** @param {string} root */
export function createManifest(root = repoRoot) {
  const adrFiles = readdirSync(resolve(root, "docs/adr"), { withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.endsWith(".md"))
    .map((entry) => entry.name)
    .sort();
  return [
    ...documents.map(([source, output, title, description]) => ({ source, output, title, description })),
    ...adrFiles.map((file) => ({ source: `docs/adr/${file}`, output: `adr/${file.toLowerCase()}` })),
  ];
}

/**
 * @param {string} markdown
 * @param {Document} document
 * @param {Omit<LinkContext, "source"> & {preRelease: boolean}} options
 */
export function renderDocument(markdown, document, { preRelease, ...context }) {
  const { source } = document;
  const { title: heading, body } = stripLeadingHeading(stripFrontmatter(markdown));
  const title = document.title ?? heading;
  if (!title) throw new Error(`Expected a document title for ${source}`);

  const label = title.replace(/^(ADR-\d+)\s+[—–-]\s+/, "$1: ");
  const description = document.description ?? `Slipcase architecture record: ${label.replace(/^ADR-\d+:\s*/, "")}.`;
  const frontmatter = [
    "---",
    `title: ${JSON.stringify(title)}`,
    `description: ${JSON.stringify(description)}`,
    `editUrl: ${JSON.stringify(`${repoUrl}/edit/master/${encodeRepoPath(source)}`)}`,
  ];
  if (source.startsWith("docs/adr/")) {
    frontmatter.push("sidebar:", `  label: ${JSON.stringify(label)}`);
  }
  frontmatter.push("---");

  const note = preRelease && source === "docs/install.md" ? `${preReleaseNote}\n\n` : "";
  const content = note + rewriteMarkdown(body, { ...context, source });
  return `${frontmatter.join("\n")}\n\n${content}${content.endsWith("\n") ? "" : "\n"}`;
}

export function syncDocs() {
  const manifest = createManifest();
  const preRelease = parsePreRelease(readFileSync(resolve(repoRoot, "website/src/config/site.ts"), "utf8"));
  const routes = new Map(manifest.map(({ source, output }) => [source, `${syncedSlug}/${output.slice(0, -3)}`]));
  const isDirectory = (path) => statSync(resolve(repoRoot, path), { throwIfNoEntry: false })?.isDirectory() ?? false;
  const generated = manifest.map((document) => ({
    output: document.output,
    content: renderDocument(readFileSync(resolve(repoRoot, document.source), "utf8"), document, {
      preRelease,
      routes,
      isDirectory,
    }),
  }));

  const outputDir = resolve(repoRoot, contentDir, syncedSlug);
  rmSync(outputDir, { recursive: true, force: true });
  for (const { output, content } of generated) {
    const file = resolve(outputDir, output);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, content);
  }
  return manifest;
}

function main() {
  const manifest = syncDocs();
  const adrCount = manifest.filter(({ output }) => output.startsWith("adr/")).length;
  console.log(`Synced ${manifest.length} documents (${manifest.length - adrCount} guides and project documents, ${adrCount} ADRs).`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) main();
