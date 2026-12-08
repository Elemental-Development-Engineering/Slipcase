import { expect, test, type Page } from "@playwright/test";
import { apiJson, horizontalOverflow, login, makeJpeg, undersizedControls } from "./support";

const HEADER = 'header:has(button[aria-label="Display preferences"])';

// Photos against the real backend: the multipart XHR upload (session cookie, CSRF header,
// Idempotency-Key), the IMAGE_VARIANTS job run by the in-process worker (JOBS_ENABLED is on by
// default and start-backend.mjs leaves it on), and the authenticated variant <img> under the
// backend's own Content-Security-Policy. Runs in the "photos-phone" and "photos-desktop" projects.

/**
 * `vite preview` serves the SPA without the backend's security headers, so give every document the
 * backend's real CSP (read from an API response, not copied here) and record any violation.
 */
async function enforceBackendCsp(page: Page): Promise<string> {
  const csp = (await page.request.get("/readyz")).headers()["content-security-policy"];
  expect(csp, "backend CSP header").toBeTruthy();
  await page.route("**/*", async (route) => {
    if (route.request().resourceType() !== "document") return route.fallback();
    const res = await route.fetch();
    await route.fulfill({ response: res, headers: { ...res.headers(), "content-security-policy": csp! } });
  });
  await page.addInitScript(() => {
    const w = window as unknown as { cspViolations: string[] };
    w.cspViolations = [];
    document.addEventListener("securitypolicyviolation", (e) => w.cspViolations.push(`${e.violatedDirective} ${e.blockedURI}`));
  });
  return csp!;
}

test("upload a photo on a Work, see the 320 thumbnail and open the 1200 lightbox", async ({ page }, info) => {
  const csp = await enforceBackendCsp(page);
  expect(csp).toContain("img-src 'self'");
  await login(page);
  const title = `E2E Photo ${info.project.name}`;
  const created = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title, metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "HARDCOVER", quantity: 1 }] },
    holding: { ownership_kind: "PHYSICAL" },
  });
  await page.goto(`/works/${created.work.id}`);
  await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
  await page.getByRole("button", { name: "Open photos" }).click();
  await expect(page).toHaveURL(/\?tab=photos$/);
  const panel = page.getByRole("region", { name: "Photos" });
  await expect(panel.getByText("No photos yet.")).toBeVisible();
  // No horizontal page scroll (a wider page makes a phone zoom out and misplaces every tap).
  expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

  const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
  await panel.getByRole("button", { name: "Add photo" }).click();
  const sheet = page.getByRole("dialog", { name: "Add photo" });
  await sheet.getByRole("checkbox", { name: /Use as the main photo/ }).check();
  const [picker] = await Promise.all([
    page.waitForEvent("filechooser"),
    sheet.getByRole("button", { name: "Choose from library" }).click(),
  ]);
  await picker.setFiles({ name: "cover.jpg", mimeType: "image/jpeg", buffer: await makeJpeg(page) });
  await expect(sheet).toBeHidden();
  const res = await upload;
  expect(res.status()).toBe(201);
  const headers = res.request().headers();
  expect(headers["x-csrf-token"]).toBeTruthy();
  expect(headers["idempotency-key"]).toBeTruthy();
  expect(headers["content-type"]).toMatch(/^multipart\/form-data; boundary=/);
  const image = (await res.json()) as { id: string; owner: { kind: string; id: string }; mime_type: string };
  expect(image.owner).toEqual({ kind: "WORK", id: created.work.id });
  expect(image.mime_type).toBe("image/jpeg");

  // The worker makes the variants; the panel polls, then swaps in the authenticated 320 <img>.
  const thumb = panel.getByRole("img", { name: /photo$/ }).first();
  await expect(thumb).toHaveAttribute("src", `/api/v1/images/${image.id}/variant/320`, { timeout: 30_000 });
  await expect.poll(() => thumb.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth), { timeout: 15_000 }).toBe(320);

  await panel.getByRole("button", { name: /^Open cover/ }).click();
  const dialog = page.getByRole("dialog");
  const large = dialog.getByRole("img");
  await expect(large).toHaveAttribute("src", `/api/v1/images/${image.id}/variant/1200`);
  await expect.poll(() => large.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth), { timeout: 15_000 }).toBe(1200);
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(dialog).toBeHidden();

  // The variant needs the session: the same URL without the cookie is refused.
  const bare = await fetch(new URL(`/api/v1/images/${image.id}/variant/320`, page.url()));
  expect(bare.status).toBe(401);

  expect(await page.evaluate(() => (window as unknown as { cspViolations: string[] }).cspViolations)).toEqual([]);
});

test("the admin header and pages fit small phones with no horizontal scroll", async ({ page }) => {
  await login(page);
  const nav = page.getByRole("navigation", { name: "Main" });
  for (const width of [360, 320]) {
    await page.setViewportSize({ width, height: 740 });
    for (const path of ["/", "/library", "/add", "/places", "/settings"]) {
      await page.goto(path);
      await expect(nav.getByRole("button", { name: /^More/ })).toBeVisible();
      const overflow = await horizontalOverflow(page);
      expect(overflow, `${path} at ${width}px`).toBeLessThanOrEqual(0);
    }
    // Tap targets stay at least 44 px, with the labels kept for screen readers.
    for (const name of ["Home", "Library", "Activity", "Scan"]) {
      const box = await nav.getByRole("link", { name }).boundingBox();
      expect(box!.height, `${name} height at ${width}px`).toBeGreaterThanOrEqual(44);
      expect(box!.width, `${name} width at ${width}px`).toBeGreaterThanOrEqual(44);
    }
    await expect(page.getByRole("link", { name: "Back to Home" })).toBeVisible();
    await nav.getByRole("button", { name: /^More/ }).click();
    const more = page.getByRole("dialog", { name: "More" });
    for (const name of ["Places", "Settings", "Account"]) {
      const box = await more.getByRole("link", { name }).boundingBox();
      expect(box!.height, `${name} height at ${width}px`).toBeGreaterThanOrEqual(44);
      expect(box!.width, `${name} width at ${width}px`).toBeGreaterThanOrEqual(44);
    }
    expect(await horizontalOverflow(page), `More sheet open at ${width}px`).toBeLessThanOrEqual(0);
    expect((await more.getByRole("button", { name: /^Sign out/ }).boundingBox())!.width).toBeGreaterThanOrEqual(44);
    await page.keyboard.press("Escape");
    await expect(more).toBeHidden();
    await expect(nav.getByRole("button", { name: /^More/ })).toBeFocused();
  }
});

test("a Work with photos: no horizontal scroll and every control is a 44 px target on phones", async ({ page }, info) => {
  await login(page);
  const title = `E2E Targets ${info.project.name}`;
  const created = await apiJson<{ work: { id: string } }>(page, "POST", "/api/v1/catalog-entries", {
    work: { mode: "new", type: "BOOK", title, metadata_state: "PROVISIONAL" },
    release: { mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL", formats: [{ code: "HARDCOVER", quantity: 1 }] },
    holding: { ownership_kind: "PHYSICAL" },
  });
  await page.goto(`/works/${created.work.id}?tab=photos`);
  const panel = page.getByRole("region", { name: "Photos" });
  await expect(panel.getByText("No photos yet.")).toBeVisible();
  for (const n of [1, 2]) {
    const upload = page.waitForResponse((r) => r.url().endsWith("/api/v1/images") && r.request().method() === "POST");
    await panel.getByTestId("photo-input-library").setInputFiles({ name: `p${n}.jpg`, mimeType: "image/jpeg", buffer: await makeJpeg(page) });
    expect((await upload).status()).toBe(201);
    await expect(panel.getByTestId("photo")).toHaveCount(n);
  }

  for (const width of [360, 320]) {
    await page.setViewportSize({ width, height: 740 });
    await page.goto(`/works/${created.work.id}?tab=photos`);
    await expect(panel.getByTestId("photo")).toHaveCount(2);
    await expect(panel.getByRole("button", { name: "Move later (photo 1)" })).toHaveCount(0);
    expect(await horizontalOverflow(page), `Work page at ${width}px`).toBeLessThanOrEqual(0);
    expect(await undersizedControls(page, HEADER), `header at ${width}px`).toEqual([]);
    expect(await undersizedControls(page, 'section[aria-label="Photos"]'), `photo panel at ${width}px`).toEqual([]);
    await panel.getByRole("button", { name: /^Open / }).first().click();
    const viewer = page.getByRole("dialog");
    await expect(viewer.getByRole("button", { name: "Move later (photo 1)" })).toBeVisible();
    expect(await undersizedControls(page, '[role="dialog"]'), `viewer at ${width}px`).toEqual([]);
    expect(await horizontalOverflow(page), `viewer at ${width}px`).toBeLessThanOrEqual(0);
    await viewer.getByRole("button", { name: "Close" }).click();
  }
});

test("Sign out stays on one line in the More sheet across mobile breakpoints", async ({ page }) => {
  await login(page);
  await page.setViewportSize({ width: 660, height: 740 });
  await page.goto("/library");
  await page.getByRole("button", { name: /^More/ }).click();
  const signOut = page.getByRole("dialog", { name: "More" }).getByRole("button", { name: /^Sign out/ });
  for (const width of [320, 639, 640, 767]) {
    await page.setViewportSize({ width, height: 740 });
    const box = (await signOut.boundingBox())!;
    expect(box.height, `Sign out height at ${width}px`).toBeLessThanOrEqual(44);
    expect(box.width, `Sign out width at ${width}px`).toBeGreaterThanOrEqual(44);
    const icon = (await signOut.locator("svg").boundingBox())!;
    expect(icon.width, `Sign out icon width at ${width}px`).toBeGreaterThanOrEqual(15.9); // size-4 is 16 px
  }
});
