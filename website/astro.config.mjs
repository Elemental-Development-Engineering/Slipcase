import starlight from "@astrojs/starlight";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "astro/config";
import { sidebar } from "./src/config/sidebar.ts";
import { BASE_PATH, REPO_URL, SITE_URL, withBase } from "./src/config/site.ts";

const socialImage = new URL(withBase("/og-card.png"), SITE_URL).href;

export default defineConfig({
  site: SITE_URL,
  base: BASE_PATH,
  integrations: [
    starlight({
      title: "Slipcase",
      description: "Every copy, accounted for. Self-hosted household catalog for books, films, and TV series — physical and digital — built for humans and AI agents.",
      favicon: "/favicon.svg",
      logo: { src: "./src/assets/slipcase-mark.svg", alt: "" },
      components: {
        ThemeProvider: "./src/components/ThemeInit.astro",
        ThemeSelect: "./src/components/ThemeToggle.astro",
      },
      head: [
        { tag: "meta", attrs: { property: "og:image", content: socialImage } },
        { tag: "meta", attrs: { property: "og:image:width", content: "1200" } },
        { tag: "meta", attrs: { property: "og:image:height", content: "630" } },
        { tag: "meta", attrs: { property: "og:image:alt", content: "Slipcase — Every copy, accounted for." } },
        { tag: "meta", attrs: { name: "twitter:image", content: socialImage } },
      ],
      social: [{ icon: "github", label: "GitHub", href: REPO_URL }],
      customCss: ["./src/styles/tokens.css", "./src/styles/starlight.css"],
      sidebar,
    }),
  ],
  vite: { plugins: [tailwindcss()] },
});
