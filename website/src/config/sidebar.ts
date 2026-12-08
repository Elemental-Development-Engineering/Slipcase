import type { StarlightUserConfig } from "@astrojs/starlight/types";

export const sidebar = [
  {
    label: "Start Here",
    items: [
      { slug: "docs/what-is-slipcase" },
      { slug: "docs/core-model" },
      { slug: "docs/quick-start" },
      { slug: "docs/synced/install", label: "Install" },
    ],
  },
  {
    label: "Self-Hosting & Operations",
    items: [
      { slug: "docs/synced/deployment" },
      { slug: "docs/synced/homelab-reference" },
      { slug: "docs/synced/resilience" },
      { slug: "docs/synced/performance" },
      { slug: "docs/synced/concurrency" },
    ],
  },
  {
    label: "AI Agents, CLI & MCP",
    items: [
      { slug: "docs/synced/agent-guide" },
      { slug: "docs/synced/slipcasectl" },
      { slug: "docs/synced/agent-skill" },
      { slug: "docs/synced/agent-sample-tasks" },
    ],
  },
  {
    label: "Architecture & Security",
    items: [
      { slug: "docs/synced/domain-model" },
      { slug: "docs/synced/security" },
      { slug: "docs/synced/security-policy" },
      {
        label: "Architecture Decisions",
        collapsed: true,
        items: [{ autogenerate: { directory: "docs/synced/adr" } }],
      },
    ],
  },
  {
    label: "Project",
    items: [
      { slug: "docs/synced/changelog" },
      { slug: "docs/synced/contributing" },
    ],
  },
] satisfies NonNullable<StarlightUserConfig["sidebar"]>;
