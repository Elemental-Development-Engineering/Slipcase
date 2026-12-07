// Decode benchmark: runs every fixture through both decoders in headless Chromium against the
// PRODUCTION build (vite preview), asserts no off-host network requests, measures bundle sizes.
// Usage: pnpm test:decode   (builds first). Writes results.json next to this spike.
import { readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { brotliCompressSync, gzipSync } from "node:zlib";
import { preview } from "vite";
import { chromium } from "playwright";

const spike = resolve(import.meta.dirname, "..");
const fixtureDir = resolve(spike, "../../tests/fixtures/media/barcodes");
interface Fixture { file: string; expectedRawValue: string; expectedSymbology: string; notes: string; degradation: string | null }
const manifest: Fixture[] = JSON.parse(readFileSync(join(fixtureDir, "manifest.json"), "utf8"));

/** Canonical GTIN-13 string: UPC-E expanded to UPC-A, UPC-A left-padded with 0. */
function canon(raw: string, sym: string): string {
  let c = raw;
  if (sym === "upc_e" && c.length === 8) {
    const d = c.slice(1, 7), last = d[5]!;
    const body = "012".includes(last) ? d.slice(0, 2) + last + "0000" + d.slice(2, 5)
      : last === "3" ? d.slice(0, 3) + "00000" + d.slice(3, 5)
      : last === "4" ? d.slice(0, 4) + "00000" + d[4]
      : d.slice(0, 5) + "0000" + last;
    c = c[0] + body + c[7];
  }
  return sym === "ean_8" ? c : c.padStart(13, "0");
}

const median =(xs: number[]) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)]!;

const server = await preview({ root: spike, preview: { port: 4179, strictPort: true, host: "127.0.0.1" } });
const base = "http://127.0.0.1:4179/";
const browser = await chromium.launch();
const page = await browser.newPage();
const offHost: string[] = [];
const requested: string[] = [];
page.on("request", (r) => {
  requested.push(r.url());
  if (!r.url().startsWith(base) && !r.url().startsWith("data:") && !r.url().startsWith("blob:")) offHost.push(r.url());
});
await page.goto(base);
const hasNative: boolean = await page.evaluate(() => window.__bench.hasNative());
const nativeFormats = await page.evaluate(() => window.__bench.nativeFormats());
const userAgent =await page.evaluate(() => navigator.userAgent);

type Backend = "a" | "b";
const configs: { id: string; backend: Backend; forceWasm: boolean }[] = [
  { id: "A (zxing-wasm polyfill)", backend: "a", forceWasm: true },
  { id: "B (@zxing/browser)", backend: "b", forceWasm: false },
];
if (Array.isArray(nativeFormats) && ["ean_13", "ean_8", "upc_e"].every((f) => nativeFormats.includes(f))) configs.push({ id: "A (native BarcodeDetector)", backend: "a", forceWasm: false });

interface Row { config: string; file: string; expected: string; actual: string; symbology: string; ok: boolean; strict: boolean; verdict: string; medianMs: number; initMs: number; label: string }
const rows: Row[] = [];
for (const cfg of configs) {
  for (const fx of manifest) {
    const bytes = [...readFileSync(join(fixtureDir, fx.file))];
    const r = await page.evaluate(([b, f, by]) => window.__bench.decode(b as Backend, f as boolean, by as number[]), [cfg.backend, cfg.forceWasm, bytes] as const);
    const raws = r.hits.map((h) => h.rawValue);
    const exact = r.hits.find((h) => h.rawValue === fx.expectedRawValue && h.symbology === fx.expectedSymbology);
    let verdict = "PASS";
    if (!exact) {
      if (!r.hits.length) verdict = "FAIL (no read)";
      else if (raws.some((v) => v.startsWith(fx.expectedRawValue) && v.length > fx.expectedRawValue.length)) verdict = "FAIL (add-on merged)";
      else if (r.hits.some((h) => h.rawValue === fx.expectedRawValue)) verdict = `FAIL (symbology ${r.hits[0]!.symbology})`;
      else verdict = "FAIL (wrong value)";
      // The backend canonicalizes UPC-A <-> EAN-13 (leading 0) and expands UPC-E (plan 4.4 / M2-04),
      // so an equivalent GTIN-13 is a usable read even when raw/symbology differ.
      if (r.hits.some((h) => canon(h.rawValue, h.symbology) === canon(fx.expectedRawValue, fx.expectedSymbology))) {
        verdict = "PASS (equiv)";
      }
    }
    rows.push({
      config: cfg.id, file: fx.file, expected: fx.expectedRawValue,
      actual: raws.join(",") || "-", symbology: r.hits.map((h) => h.symbology).join(",") || "-",
      ok: verdict.startsWith("PASS"), strict: !!exact, verdict, medianMs: +median(r.ms).toFixed(1), initMs: +r.initMs.toFixed(0), label: r.label,
    });
  }
}
await browser.close();
await new Promise<void>((res) => server.httpServer.close(() => res()));

// Bundle sizes from dist/assets (decoder backends are separate dynamic-import chunks).
const assets = join(spike, "dist/assets");
const size = (name: string) => {
  const buf = readFileSync(join(assets, name));
  return { file: name, raw: buf.length, gzip: gzipSync(buf).length, brotli: brotliCompressSync(buf).length };
};
const files = readdirSync(assets).filter((f) => statSync(join(assets, f)).isFile());
const pick = (re: RegExp) => files.filter((f) => re.test(f)).map(size);
const bundles = {
  shell: pick(/^index-.*\.js$/),
  A_js: pick(/^a-.*\.js$/),
  A_wasm: pick(/\.wasm$/),
  B_js: pick(/^b-.*\.js$/),
};

const out = { generatedAt: new Date().toISOString(), userAgent, hasNative, nativeFormats, offHostRequests: offHost, requestCount: requested.length, bundles, rows };
writeFileSync(join(spike, "results.json"), JSON.stringify(out, null, 2) + "\n");

// Console summary
console.log(`native BarcodeDetector in headless Chromium: ${hasNative}, supported formats: ${JSON.stringify(nativeFormats)}`);
console.log(`off-host network requests: ${offHost.length}${offHost.length ? " " + offHost.join(" ") : ""}`);
for (const cfg of configs) {
  const mine = rows.filter((r) => r.config === cfg.id);
  console.log(`\n${cfg.id}: ${mine.filter((r) => r.strict).length}/${mine.length} strict pass, ${mine.filter((r) => r.ok).length}/${mine.length} incl. equivalent GTIN`);
  for (const r of mine) console.log(`  ${r.verdict.padEnd(22)} ${r.file.padEnd(36)} ${String(r.medianMs).padStart(7)} ms  got=${r.actual} ${r.symbology}`);
}
console.log("\nbundles", JSON.stringify(bundles));
if (offHost.length) {
  console.error("FAIL: off-host requests detected");
  process.exit(1);
}
process.exit(0);
