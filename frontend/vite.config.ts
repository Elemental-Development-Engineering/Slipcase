import path from "node:path";
import { configDefaults, defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Override with BACKEND_URL when :8080 is taken (e.g. several worktrees running at once).
const backend = process.env.BACKEND_URL ?? "http://localhost:8080";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "src") } },
  server: {
    port: 5173,
    proxy: {
      "/api": backend,
      "/healthz": backend,
      "/readyz": backend,
      "/openapi.json": backend,
    },
  },
  // `vite preview` (the e2e suite) reuses the dev proxy; E2E_ALLOWED_HOST lets it answer to a
  // non-loopback host name, which is how the suite gets a plain-HTTP, non-secure context.
  preview: { allowedHosts: process.env.E2E_ALLOWED_HOST ? [process.env.E2E_ALLOWED_HOST] : [] },
  build: { outDir: "dist", emptyOutDir: true },
  test: {
    globals: true,
    exclude: [...configDefaults.exclude, "e2e/**"],
    environment: "jsdom",
    setupFiles: ["./tests/setup.ts"],
    css: false,
    environmentOptions: { jsdom: { url: "https://catalog.example.lan/" } },
  },
});
