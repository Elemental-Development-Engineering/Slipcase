// Starts the real backend for the e2e suite: a fresh DATA_DIR, one admin created with the CLI
// (so no setup code has to be scraped from a log), then `python -m accession` on a free port.
// Playwright owns this process (webServer) and stops it with the rest of the suite.
import { spawn, spawnSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { startFakeAi } from "./fake-ai-server.mjs";

const { E2E_DATA_DIR: dataDir, E2E_BACKEND_PORT: port, E2E_USER: user, E2E_PASSWORD: password } = process.env;
if (!dataDir || !port || !user || !password) throw new Error("start-backend: E2E_* environment is not set");

// The AI project runs a second backend with AI switched on against a fake OpenAI-compatible server on
// loopback (E2E_AI_FAKE_PORT). The default backend never gets any AI_* variable: AI stays off there.
const fakePort = process.env.E2E_AI_FAKE_PORT && process.env.E2E_AI === "1" ? Number(process.env.E2E_AI_FAKE_PORT) : null;
const backend = path.resolve(import.meta.dirname, "../../backend");
mkdirSync(path.join(dataDir, "backups"), { recursive: true });
// BACKUP_SCHEDULE=off: no scheduled backup pauses writes mid-run; backups.spec.ts asks for one.
// AUTO_HTTPS=false: the suite reaches the app through `vite preview` on one port, so the built-in https listener
// (ADR-0014) would only grab host port 8443 (twice, with the AI backend) and offer an address the suite cannot use.
const env = { ...process.env, DATA_DIR: dataDir, BACKUP_DIR: path.join(dataDir, "backups"), BACKUP_SCHEDULE: "off", PORT: port, AUTO_HTTPS: "false", BASE_URL: `http://${process.env.E2E_ALLOWED_HOST}:${process.env.E2E_WEB_PORT}` };
if (fakePort) {
  startFakeAi(fakePort);
  Object.assign(env, {
    AI_ENABLED: "true",
    AI_ENDPOINT: `http://127.0.0.1:${fakePort}/v1`,
    AI_MODEL: "fake-vision",
    AI_API_KEY: "e2e-dummy-key",
    AI_ALLOW_PRIVATE_ENDPOINT: "true", // loopback over plain http is only allowed with this opt-in (ADR-0013)
    AI_TIMEOUT_SECONDS: "20",
    PROVIDERS_ENABLED: "none", // the cross-check must not reach a real provider from the suite
  });
}
// BASE_URL is set because `vite preview` rewrites the Host header to the backend's (changeOrigin),
// so the Origin check for the non-loopback test host can only pass against a configured base URL.

const migrate = spawnSync("uv", ["run", "accession-admin", "migrate"], { cwd: backend, env, stdio: "inherit" });
if (migrate.status !== 0) process.exit(migrate.status ?? 1);

const admin = spawnSync("uv", ["run", "accession-admin", "create-admin", "--username", user, "--display-name", "E2E Admin", "--password-stdin"], {
  cwd: backend,
  env,
  input: `${password}\n`,
  stdio: ["pipe", "inherit", "inherit"],
});
if (admin.status !== 0) process.exit(admin.status ?? 1);

const server = spawn("uv", ["run", "python", "-m", "accession"], { cwd: backend, env, stdio: "inherit" });
for (const sig of ["SIGTERM", "SIGINT"]) process.on(sig, () => server.kill(sig));
server.on("exit", (code) => process.exit(code ?? 0));
