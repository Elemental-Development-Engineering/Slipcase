import { defineConfig } from "vite";
import { existsSync, readFileSync } from "node:fs";

// Optional HTTPS for phone testing: put mkcert output in ./certs (see README).
const https =
  existsSync("certs/key.pem") && existsSync("certs/cert.pem")
    ? { key: readFileSync("certs/key.pem"), cert: readFileSync("certs/cert.pem") }
    : undefined;

export default defineConfig({
  server: { https },
  preview: { https },
  build: { target: "es2022" },
});
