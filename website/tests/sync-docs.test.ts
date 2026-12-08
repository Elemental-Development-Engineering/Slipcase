import { existsSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  createManifest,
  parsePreRelease,
  renderDocument,
  rewriteLinkTarget,
  rewriteMarkdown,
  stripFrontmatter,
  stripLeadingHeading,
  syncDocs,
} from "../scripts/sync-docs.mjs";
import { sidebar } from "../src/config/sidebar";

const repoUrl = "https://github.com/Elemental-Development-Engineering/Slipcase";
const root = new URL("../../", import.meta.url);
const content = new URL("website/src/content/docs/", root);
const synced = new URL("docs/synced/", content);
const install = "docs/install.md";
const adr = "docs/adr/ADR-0001-greenfield-single-container.md";
const routes = new Map([
  [install, "docs/synced/install"],
  ["docs/deployment.md", "docs/synced/deployment"],
  ["docs/domain-model.md", "docs/synced/domain-model"],
  [adr, "docs/synced/adr/adr-0001-greenfield-single-container"],
]);
const isDirectory = (path: string) => path === "backend" || path === "docs/reviews";
const context = { source: install, routes, isDirectory };

const preReleaseNote = ":::note[v1.0 in preparation]\n"
  + "Published image and installer URLs activate once `v1.0.0` is tagged. For pre-release testing, use an offline side-loaded bundle.\n"
  + ":::";

describe("Markdown links", () => {
  it.each(["", "/Slipcase"])("uses the current page route under the %s base", (base) => {
    const link = rewriteLinkTarget("deployment.md#restore", context);

    expect(link).toBe("../deployment/#restore");
    expect(new URL(link, `https://example.test${base}/docs/synced/install/`).pathname)
      .toBe(`${base}/docs/synced/deployment/`);
  });

  it("rewrites links between ADRs and top-level synced documents in both directions", () => {
    expect(rewriteLinkTarget("../domain-model.md", { ...context, source: adr }))
      .toBe("../../domain-model/");
    expect(rewriteLinkTarget("adr/ADR-0001-greenfield-single-container.md#decision", context))
      .toBe("../adr/adr-0001-greenfield-single-container/#decision");
  });

  it.each([
    ["spec.md#scope", "blob/master/docs/spec.md#scope"],
    ["../LICENSE", "blob/master/LICENSE"],
    ["../backend/slipcase/app.py?plain=1#L10", "blob/master/backend/slipcase/app.py?plain=1#L10"],
    ["guides/garage-agent-rc-sideload.md", "blob/master/docs/guides/garage-agent-rc-sideload.md"],
    ["reviews/", "tree/master/docs/reviews"],
    ["../backend#readme", "tree/master/backend#readme"],
    ["guides/host%20setup.md", "blob/master/docs/guides/host%20setup.md"],
  ])("rewrites %s to a GitHub repository URL", (target, expected) => {
    expect(rewriteLinkTarget(target, context)).toBe(`${repoUrl}/${expected}`);
  });

  it.each(["https://example.test/#result", "http://example.test", "mailto:help@example.test", "//example.test", "#section"])(
    "preserves %s in both link forms",
    (target) => {
      const markdown = `[Link](${target})\n\n[definition]: ${target}\n`;
      expect(rewriteMarkdown(markdown, context)).toBe(markdown);
    },
  );

  it("rewrites destinations in inline links and reference definitions and keeps labels and titles", () => {
    const markdown = [
      '[Restore [details]](<deployment.md#restore> "Recovery")',
      '[`docs/reviews/`](reviews/)',
      '[Plan](spec.md#scope)',
      '',
      '[network]: deployment.md#3-network-profiles "Serve Slipcase"',
      '[holding]:',
      '  <domain-model.md#holdings>',
      '[file]: <guides/host setup.md>',
    ].join("\n");

    expect(rewriteMarkdown(markdown, context)).toBe([
      '[Restore [details]](<../deployment/#restore> "Recovery")',
      '[`docs/reviews/`](' + repoUrl + '/tree/master/docs/reviews)',
      '[Plan](' + repoUrl + '/blob/master/docs/spec.md#scope)',
      '',
      '[network]: ../deployment/#3-network-profiles "Serve Slipcase"',
      '[holding]:',
      '  <../domain-model/#holdings>',
      '[file]: <' + repoUrl + '/blob/master/docs/guides/host%20setup.md>',
    ].join("\n"));
  });

  it("leaves fenced examples intact and rewrites prose after the closing fence", () => {
    const fences = [
      '````markdown',
      '[Example](deployment.md) <owner>',
      '```',
      '[definition]: deployment.md#restore',
      '````',
      '',
      '> ~~~md',
      '> [Example](deployment.md) <path>',
      '> ~~~~',
      '',
      '   ```sh',
      '   [Example](deployment.md)',
      '   ```',
      '',
    ].join("\r\n");
    expect(rewriteMarkdown(fences + "[Restore](deployment.md#restore)", context)).toBe(
      fences + "[Restore](../deployment/#restore)",
    );
  });

  it("leaves inline code, including multiline spans and different backtick runs, intact", () => {
    const examples = [
      '`[Example](deployment.md) <owner>`',
      '`` `[Example](deployment.md)` <path> ``',
      '``a line of inline code',
      '[Example](deployment.md) <path>``',
      '',
      '\\[Escaped](deployment.md)',
      '',
      '`Unmatched opener',
      '',
    ].join("\n");
    expect(rewriteMarkdown(examples + "[Restore](deployment.md#restore)", context)).toBe(
      examples + "[Restore](../deployment/#restore)",
    );
  });
});

describe("Starlight document rendering", () => {
  it("strips existing frontmatter and the leading H1 while keeping later headings", () => {
    const source = "\uFEFF---\r\nname: slipcase\r\ndescription: |\r\n  Runtime instructions.\r\n---\r\n\r\n"
      + "# Slipcase catalog ###\r\n\r\nFirst paragraph.\r\n\r\n## Connect\r\n\r\n# Appendix\r\n";
    const { title, body } = stripLeadingHeading(stripFrontmatter(source));

    expect(title).toBe("Slipcase catalog");
    expect(body).toBe("First paragraph.\r\n\r\n## Connect\r\n\r\n# Appendix\r\n");
    expect(stripLeadingHeading("```md\n# Example\n```\n").title).toBeUndefined();
    expect(stripFrontmatter("Body\n\n---\nText\n---\n")).toBe("Body\n\n---\nText\n---\n");
  });

  it.each([true, false])("renders the install aside only when preRelease is %s", (preRelease) => {
    const document = { source: install, output: "install.md", title: "Install Slipcase", description: "Install the catalog." };
    const rendered = renderDocument("# Canonical heading\n\nStart here.\n", document, {
      routes,
      preRelease: parsePreRelease(`const release = { preRelease:\t${preRelease}, };`),
    });

    expect(rendered).toContain('title: "Install Slipcase"');
    expect(rendered).toContain('description: "Install the catalog."');
    expect(rendered).toContain(`editUrl: "${repoUrl}/edit/master/docs/install.md"`);
    expect(stripFrontmatter(rendered).trimStart()).toBe(
      preRelease ? `${preReleaseNote}\n\nStart here.\n` : "Start here.\n",
    );
  });

  it("rejects a missing or invalid pre-release flag", () => {
    expect(() => parsePreRelease('const release = { preRelease: "true" };')).toThrow(/boolean preRelease/);
  });

  it("preserves legitimate HTML and autolinks and escapes placeholders in prose", () => {
    const markdown = 'Replace <owner>, <nas-user>, <path>, and <x.y.z>. `<owner>` and \\<path\\> stay.\n'
      + '<details open><summary>Example</summary><br /></details>\n'
      + '<https://example.test/docs> <mailto:help@example.test> <help@example.test>\n'
      + '<!-- [Example](deployment.md) <owner> -->';

    expect(rewriteMarkdown(markdown, context)).toBe(markdown.replace(
      '<owner>, <nas-user>, <path>, and <x.y.z>',
      '\\<owner\\>, \\<nas-user\\>, \\<path\\>, and \\<x.y.z\\>',
    ));
  });
});

type SidebarItem = { slug: string } | { items: readonly SidebarItem[] } | { autogenerate: { directory: string } };

function explicitSlugs(items: readonly SidebarItem[]): string[] {
  return items.flatMap((item) => {
    if ("slug" in item) return [item.slug];
    if ("items" in item) return explicitSlugs(item.items);
    return [];
  });
}

describe("repository documentation sync", () => {
  it("regenerates the entire manifest, every ADR, and the sidebar targets", () => {
    const stale = new URL("stale-test-file.md", synced);
    // The output directory may not exist in a fresh checkout.
    syncDocs();
    writeFileSync(stale, "Stale generated file.\n");

    try {
      const manifest = syncDocs();
      expect(manifest).toEqual(createManifest());
      expect(existsSync(stale)).toBe(false);
      expect(manifest.filter(({ output }) => !output.startsWith("adr/")).map(({ source }) => source)).toEqual([
        "docs/install.md", "docs/deployment.md", "docs/guides/garage-agent-hermes.md",
        "docs/resilience.md", "docs/performance.md", "docs/concurrency.md", "docs/agent-guide.md",
        "clients/slipcasectl/README.md", "clients/agent-skill/slipcase/SKILL.md", "docs/agent-sample-tasks.md",
        "docs/domain-model.md", "docs/security.md", "SECURITY.md", "CHANGELOG.md", "CONTRIBUTING.md",
      ]);

      const generated = readdirSync(synced, { recursive: true, withFileTypes: true })
        .filter((entry) => entry.isFile())
        .map((entry) => relative(fileURLToPath(synced), join(entry.parentPath, entry.name)));
      expect(generated.sort()).toEqual(manifest.map(({ output }) => output).sort());
      expect(explicitSlugs(sidebar)).toHaveLength(18);
      for (const slug of explicitSlugs(sidebar)) {
        expect(existsSync(new URL(`${slug}.md`, content)), slug).toBe(true);
      }
      expect(existsSync(new URL("404.md", content))).toBe(true);

      for (const { source, output } of manifest) {
        const page = readFileSync(new URL(output, synced), "utf8");
        expect(page, output).toMatch(/^---\ntitle: ".+"\ndescription: ".+"\n/);
        expect(page, output).toContain(`editUrl: "${repoUrl}/edit/master/${source}"`);
        expect(stripLeadingHeading(stripFrontmatter(page)).title, output).toBeUndefined();
      }

      const adrFiles = readdirSync(new URL("docs/adr/", root)).filter((file) => file.endsWith(".md")).sort();
      expect(adrFiles.length).toBeGreaterThanOrEqual(15);
      expect(manifest.filter(({ output }) => output.startsWith("adr/")).map(({ output }) => output))
        .toEqual(adrFiles.map((file) => `adr/${file.toLowerCase()}`));
      for (const file of adrFiles) {
        const source = readFileSync(new URL(`docs/adr/${file}`, root), "utf8");
        const heading = stripLeadingHeading(stripFrontmatter(source)).title;
        const page = readFileSync(new URL(`adr/${file.toLowerCase()}`, synced), "utf8");
        expect(page, file).toContain(`title: ${JSON.stringify(heading)}`);
        expect(page, file).toMatch(/\nsidebar:\n  label: "(?:ADR-\d+: |M0 decisions brief)/);
      }

      const skill = readFileSync(new URL("agent-skill.md", synced), "utf8");
      expect(stripFrontmatter(skill).trimStart()).toMatch(/^Slipcase is the household's catalog/);
      const installPage = readFileSync(new URL("install.md", synced), "utf8");
      const status = readFileSync(new URL("website/src/config/site.ts", root), "utf8");
      expect(installPage.includes(preReleaseNote)).toBe(parsePreRelease(status));
    } finally {
      rmSync(stale, { force: true });
    }
  });
});
