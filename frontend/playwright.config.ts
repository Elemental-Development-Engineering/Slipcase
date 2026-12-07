import { mkdtempSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

/** A free TCP port. The config is evaluated by the runner and each worker; env set here is inherited. */
async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once("error", reject);
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address() as net.AddressInfo;
      s.close(() => resolve(port));
    });
  });
}

process.env.E2E_DATA_DIR ??= mkdtempSync(path.join(os.tmpdir(), "accession-e2e-"));
process.env.E2E_BACKEND_PORT ??= String(await freePort());
process.env.E2E_WEB_PORT ??= String(await freePort());
// A second backend (and web server) with AI on, against a fake model server, for the AI projects only.
process.env.E2E_AI_DATA_DIR ??= mkdtempSync(path.join(os.tmpdir(), "accession-e2e-ai-"));
process.env.E2E_AI_BACKEND_PORT ??= String(await freePort());
process.env.E2E_AI_WEB_PORT ??= String(await freePort());
process.env.E2E_AI_FAKE_PORT ??= String(await freePort());
process.env.E2E_USER ??= "e2e";
process.env.E2E_PASSWORD ??= "e2e-correct-horse-battery";
/** Resolves to 127.0.0.1 only inside the browser (host-resolver-rules); Chromium treats it as insecure. */
process.env.E2E_ALLOWED_HOST ??= "insecure.test";

const web = Number(process.env.E2E_WEB_PORT);
const secureOrigin = `http://127.0.0.1:${web}`;
const aiOrigin = `http://127.0.0.1:${process.env.E2E_AI_WEB_PORT}`;
const insecureOrigin = `http://insecure.test:${web}`;

export default defineConfig({
  testDir: "e2e",
  testMatch: "*.spec.ts",
  // One shared backend and database; the tests build on each other's data, so run serially.
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  reporter: [["list"]],
  globalTeardown: "./e2e/global-teardown.ts",
  use: { trace: "retain-on-failure" },
  webServer: [
    {
      command: "node e2e/start-backend.mjs",
      url: `http://127.0.0.1:${process.env.E2E_BACKEND_PORT}/readyz`,
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      // The production build, served by `vite preview`, which proxies /api to the backend.
      command: `pnpm exec vite preview --host 127.0.0.1 --port ${web} --strictPort`,
      url: secureOrigin,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { BACKEND_URL: `http://127.0.0.1:${process.env.E2E_BACKEND_PORT}` },
    },
    {
      // Backend 2: AI on, endpoint = the fake model server, a dummy key (env names as in .env.example).
      command: "node e2e/start-backend.mjs",
      url: `http://127.0.0.1:${process.env.E2E_AI_BACKEND_PORT}/readyz`,
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
      env: { E2E_AI: "1", E2E_DATA_DIR: process.env.E2E_AI_DATA_DIR, E2E_BACKEND_PORT: process.env.E2E_AI_BACKEND_PORT, E2E_WEB_PORT: process.env.E2E_AI_WEB_PORT, E2E_ALLOWED_HOST: "127.0.0.1" },
    },
    {
      command: `pnpm exec vite preview --host 127.0.0.1 --port ${process.env.E2E_AI_WEB_PORT} --strictPort`,
      url: aiOrigin,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { BACKEND_URL: `http://127.0.0.1:${process.env.E2E_AI_BACKEND_PORT}` },
    },
  ],
  projects: [
    {
      // Secure context (127.0.0.1) with a fake camera: the live scanner path starts for real.
      name: "secure",
      testMatch: ["scan-typed.spec.ts", "scan-retry.spec.ts", "metadata-optional.spec.ts", "ai-off.spec.ts"],
      use: {
        ...devices["Desktop Chrome"],
        baseURL: secureOrigin,
        launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] },
      },
    },
    {
      // Photos at phone width (touch, mobile viewport) and at desktop width.
      name: "photos-phone",
      testMatch: "photos.spec.ts",
      use: { ...devices["Pixel 7"], baseURL: secureOrigin },
    },
    {
      // 360x740 (the spec also checks 320 wide): the smallest phones still in use.
      name: "photos-phone-small",
      testMatch: "photos.spec.ts",
      use: { ...devices["Pixel 7"], viewport: { width: 360, height: 740 }, baseURL: secureOrigin },
    },
    {
      // Every main screen at phone widths: 44 px tap targets and no horizontal scroll.
      name: "phone-sweep",
      testMatch: "phone-targets.spec.ts",
      use: { ...devices["Pixel 7"], baseURL: secureOrigin },
    },
    {
      // M5 gate through the UI: two people, a reread, an unowned book, grants enforced.
      name: "activity",
      testMatch: "activity.spec.ts",
      use: { ...devices["Desktop Chrome"], baseURL: secureOrigin },
    },
    {
      // M6-07: issue a token in Settings -> Agents, use it against the API, revoke it.
      name: "agents",
      testMatch: "agents.spec.ts",
      use: { ...devices["Desktop Chrome"], baseURL: secureOrigin },
    },
    {
      // M8-02: an admin backs up from Settings; a non-admin never sees the button or the routes.
      name: "backups",
      testMatch: "backups.spec.ts",
      use: { ...devices["Desktop Chrome"], baseURL: secureOrigin },
    },
    {
      // M6-06: an agent files proposals over REST; the sponsor approves, rejects and resolves a stale one.
      name: "review",
      testMatch: "review.spec.ts",
      use: { ...devices["Desktop Chrome"], baseURL: secureOrigin },
    },
    {
      // M7: optional AI intake against the AI-enabled backend and the fake model server.
      name: "ai",
      testMatch: "ai.spec.ts",
      use: { ...devices["Desktop Chrome"], baseURL: aiOrigin },
    },
    {
      // M7: the AI screens at phone widths (44 px targets, no sideways scroll).
      name: "ai-phone",
      testMatch: "ai-phone.spec.ts",
      use: { ...devices["Pixel 7"], baseURL: aiOrigin },
    },
    {
      // M8-07: axe-core on every main screen, as admin and as viewer, in light and dark, at desktop width.
      name: "a11y-desktop",
      testMatch: "a11y.spec.ts",
      use: {
        ...devices["Desktop Chrome"],
        baseURL: secureOrigin,
        launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] },
      },
    },
    {
      // M8-07: the same sweep at a phone size (touch, Pixel 7).
      name: "a11y-phone",
      testMatch: "a11y.spec.ts",
      use: {
        ...devices["Pixel 7"],
        baseURL: secureOrigin,
        launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] },
      },
    },
    // M8-07: keyboard-only flows in all three engines (Safari is WebKit).
    { name: "keyboard-chromium", testMatch: "keyboard.spec.ts", use: { ...devices["Desktop Chrome"], baseURL: secureOrigin } },
    { name: "keyboard-firefox", testMatch: "keyboard.spec.ts", use: { ...devices["Desktop Firefox"], baseURL: secureOrigin } },
    { name: "keyboard-webkit", testMatch: "keyboard.spec.ts", use: { ...devices["Desktop Safari"], baseURL: secureOrigin } },
    {
      name: "photos-desktop",
      testMatch: "photos.spec.ts",
      use: { ...devices["Desktop Chrome"], baseURL: secureOrigin },
    },
    {
      // Plain HTTP on a non-loopback host name: window.isSecureContext is false, like a LAN install.
      name: "insecure-http",
      testMatch: ["scan-photo.spec.ts", "scenario-17.spec.ts"],
      use: {
        ...devices["Desktop Chrome"],
        baseURL: insecureOrigin,
        launchOptions: { args: [`--host-resolver-rules=MAP insecure.test 127.0.0.1`] },
      },
    },
  ],
});
