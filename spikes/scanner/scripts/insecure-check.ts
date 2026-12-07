// Manual check: load the dev server over a plain-HTTP LAN URL (insecure context) and verify the
// camera is disabled, the sentence is shown, and photo decode still works.
// Usage: pnpm exec tsx scripts/insecure-check.ts http://<lan-ip>:5173/
import { resolve } from "node:path";
import { chromium } from "playwright";

const url = process.argv[2];
if (!url) throw new Error("pass the plain-HTTP LAN URL");
const browser = await chromium.launch();
const page = await browser.newPage();
await page.addInitScript(() => {
  // Fail loudly if the app ever touches the camera in an insecure context.
  (window as unknown as { __gum: number }).__gum = 0;
  if (navigator.mediaDevices) {
    const orig = navigator.mediaDevices.getUserMedia?.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = (...a) => {
      (window as unknown as { __gum: number }).__gum++;
      return orig!(...a);
    };
  }
});
await page.goto(url);
const secure = await page.evaluate(() => window.isSecureContext);
const bannerVisible = await page.isVisible("#insecure");
const startDisabled = await page.isDisabled("#btn-start");
await page.setInputFiles("#file", resolve(import.meta.dirname, "../../../tests/fixtures/media/barcodes/isbn13-978.png"));
await page.waitForFunction(() => document.getElementById("s-result")!.textContent !== "-");
const result = await page.textContent("#s-result");
const gum = await page.evaluate(() => (window as unknown as { __gum: number }).__gum);
console.log(JSON.stringify({ secure, bannerVisible, startDisabled, photoResult: result, getUserMediaCalls: gum }));
await browser.close();
