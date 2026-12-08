import { randomUUID } from "node:crypto";
import { expect, type Page } from "@playwright/test";

export const USER = process.env.E2E_USER ?? "e2e";
export const PASSWORD = process.env.E2E_PASSWORD ?? "";

/** ISBN-13 with a correct check digit from a 9-digit stem (978 prefix, so it is a book). */
export function isbn13(stem9: string): string {
  const body = `978${stem9}`;
  const sum = [...body].reduce((n, d, i) => n + Number(d) * (i % 2 === 0 ? 1 : 3), 0);
  return `${body}${(10 - (sum % 10)) % 10}`;
}

export async function login(page: Page): Promise<void> {
  await loginAs(page, USER, PASSWORD, "Scan");
}

/** Sign in through the form as any user; `landmark` is a nav link that proves the shell rendered (a viewer has no Scan). */
export async function loginAs(page: Page, username: string, password: string, landmark = "Library"): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /sign in|log in/i }).click();
  await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: landmark, exact: true })).toBeVisible();
}

/**
 * Same-origin API call made from inside the page (cookie, CSRF and Origin exactly as the app sends
 * them), for arranging and checking data. Runs in the browser because the plain-HTTP project's
 * host name only resolves there.
 */
export async function apiJson<T>(
  page: Page,
  method: "GET" | "POST" | "PATCH",
  url: string,
  data?: unknown,
  /** Extra headers (e.g. If-Match); `idempotent: false` leaves Idempotency-Key off (secret-bearing routes). */
  opts: { headers?: Record<string, string>; idempotent?: boolean } = {},
): Promise<T> {
  const out = await page.evaluate(
    async ({ method, url, data, key, extra }) => {
      const me = (await (await fetch("/api/v1/auth/me")).json()) as { csrf_token: string };
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": me.csrf_token, ...(key && { "Idempotency-Key": key }), ...extra },
        ...(data !== undefined && { body: JSON.stringify(data) }),
      });
      return { status: res.status, body: (await res.json()) as unknown };
    },
    { method, url, data, key: opts.idempotent === false ? null : randomUUID(), extra: opts.headers ?? {} },
  );
  expect(out.status, `${method} ${url}: ${JSON.stringify(out.body)}`).toBeLessThan(300);
  return out.body as T;
}

/** Issue an agent token sponsored by the signed-in admin (secret-bearing: no Idempotency-Key). */
export async function issueAgentToken(page: Page, name: string, scopes: string[]): Promise<string> {
  const me = await apiJson<{ user: { id: string } }>(page, "GET", "/api/v1/auth/me");
  const issued = await apiJson<{ token: string }>(page, "POST", "/api/v1/agent-tokens", { name, sponsor_user_id: me.user.id, scopes }, { idempotent: false });
  return issued.token;
}

/** A REST call as an agent: bearer token, no cookie or CSRF. */
export async function asAgent<T>(page: Page, token: string, method: "GET" | "POST", url: string, data?: unknown, expected = 200): Promise<T> {
  const res = await page.request.fetch(url, {
    method,
    headers: { Authorization: `Bearer ${token}`, ...(method === "POST" && { "Idempotency-Key": randomUUID() }) },
    ...(data !== undefined && { data }),
  });
  expect(res.status(), `${method} ${url} as agent: ${await res.text()}`).toBe(expected);
  return (await res.json()) as T;
}

export async function ensureLocation(page: Page, name: string): Promise<void> {
  const list = await apiJson<{ items: { name: string }[] }>(page, "GET", "/api/v1/locations?limit=200");
  if (!list.items.some((l) => l.name === name)) await apiJson(page, "POST", "/api/v1/locations", { name });
}

/** Total owned copies across the works with exactly this title. */
export async function holdingsOfTitle(page: Page, title: string): Promise<number> {
  const found = await apiJson<{ items: { title: string; owned_holding_count: number }[] }>(page, "GET", `/api/v1/search?q=${encodeURIComponent(title)}`);
  return found.items.filter((w) => w.title === title).reduce((n, w) => n + w.owned_holding_count, 0);
}

/**
 * Pixels by which the page is wider than the layout viewport. `window.innerWidth` is wrong for this:
 * under mobile emulation it grows with the page, so the difference is always 0. Compare the document's
 * `scrollWidth` with its `clientWidth` (the layout viewport) instead.
 */
export async function horizontalOverflow(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

/**
 * Visible interactive elements. File inputs are excluded: the app keeps them `sr-only` and drives them
 * from real 44 px buttons (a hidden input is not keyboard-reachable on its own).
 */
export const CONTROL_SELECTOR = "a[href], button, select, input:not([type=hidden]):not([type=file]), [role=button], summary";

/**
 * Visible interactive controls inside `scope` (a CSS selector) whose box is smaller than `min` x `min`.
 * Returns "tag label WxH" strings (H is the shortest line box of a wrapped inline element), empty when all
 * are large enough. Every box of a wrapped element is measured (`getClientRects`), not just their union.
 */
export async function undersizedControls(page: Page, scope: string, min = 44, allow = ""): Promise<string[]> {
  return page.evaluate(
    ({ scope, min, sel, allow }) => {
      const out: string[] = [];
      for (const root of document.querySelectorAll(scope)) {
        for (const el of root.querySelectorAll(sel)) {
          if (allow && el.matches(allow)) continue; // documented inline-prose links only
          const style = getComputedStyle(el);
          // A checkbox or radio is tapped through its wrapping <label>, so the label is its target.
          const target = el.matches("input[type=checkbox], input[type=radio]") ? (el.closest("label") ?? el) : el;
          const r = target.getBoundingClientRect();
          if (style.visibility === "hidden" || style.display === "none" || r.width === 0 || r.height === 0) continue;
          // Visually hidden until focused (the skip link: Tailwind sr-only, a 1 px clipped box): not a tap target.
          if (style.clip === "rect(0px, 0px, 0px, 0px)" || style.clipPath === "inset(50%)") continue;
          // An inline element that wraps has one box per line; the union box hides that each line is
          // only a text line tall. Every non-empty line box must be tall enough, and the element wide enough.
          const lines = Array.from(target.getClientRects()).filter((b) => b.width > 0 && b.height > 0);
          const shortest = Math.min(r.height, ...lines.map((b) => b.height));
          if (r.width < min - 0.01 || shortest < min - 0.01) {
            const label = el.getAttribute("aria-label") || (el.textContent ?? "").trim() || el.tagName;
            out.push(`${el.tagName.toLowerCase()} "${label}" ${Math.round(r.width * 10) / 10}x${Math.round(shortest * 10) / 10}`);
          }
        }
      }
      return out;
    },
    { scope, min, sel: CONTROL_SELECTOR, allow },
  );
}

/** A JPEG made by the browser's canvas encoder, so no binary fixture is committed. */
export async function makeJpeg(page: Page): Promise<Buffer> {
  const b64 = await page.evaluate(() => {
    const c = document.createElement("canvas");
    c.width = 1300; // wider than 1200, so both variants are real downscales
    c.height = 1950;
    const g = c.getContext("2d")!;
    const grad = g.createLinearGradient(0, 0, c.width, c.height);
    grad.addColorStop(0, "#1d4ed8");
    grad.addColorStop(1, "#f59e0b");
    g.fillStyle = grad;
    g.fillRect(0, 0, c.width, c.height);
    g.fillStyle = "#ffffff";
    g.fillRect(200, 300, 900, 200);
    return c.toDataURL("image/jpeg", 0.8).split(",")[1]!;
  });
  return Buffer.from(b64, "base64");
}

/** The fake OpenAI-compatible model server of the AI project (see fake-ai-server.mjs). */
export const FAKE_AI = `http://127.0.0.1:${process.env.E2E_AI_FAKE_PORT}`;

export async function fakeAiMode(page: Page, mode: "ok" | "fail"): Promise<void> {
  expect((await page.request.post(`${FAKE_AI}/__mode/${mode}`)).ok()).toBe(true);
}

/** How many chat-completion requests the fake model server has received so far. */
export async function fakeAiCount(page: Page): Promise<number> {
  return ((await (await page.request.get(`${FAKE_AI}/__count`)).json()) as { count: number }).count;
}
