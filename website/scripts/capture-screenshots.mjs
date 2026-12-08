// Run from any directory after building frontend/dist and installing frontend Chromium.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { randomBytes, randomUUID } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, renameSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const backend = fileURLToPath(new URL("../../backend/", import.meta.url));
const frontend = fileURLToPath(new URL("../../frontend/", import.meta.url));
const output = fileURLToPath(new URL("../public/screenshots/", import.meta.url));
const python = path.join(backend, ".venv", "bin", "python");
const loopback = "127.0.0.1";
const amberTitle = "The Amber Cartographer";
const amberIsbn = "9780000000101";
const editionProposal = "First Trade Edition — Corrected Map";
const evidenceNote = "Verified from copyright page and colophon photo.";
const rationale = "Confirmed edition name and publisher from the copyright page photo.";

const locations = {
  living: "Living room shelves",
  study: "Study bookcase",
  media: "Media cabinet",
  nightstand: "Nightstand",
};

const catalog = {
  amber: {
    title: amberTitle, type: "BOOK", year: 2023, creator: "Clara Vey", role: "AUTHOR",
    description: "A coastal cartographer inherits a ledger of vanished harbors. As she follows its tide marks and penciled bearings, she discovers a coastline that her own maps have quietly erased.",
    art: { title: ["The Amber", "Cartographer"], size: 67, colors: ["#133b3e", "#0a252a", "#f5dfae", "#d99f56"], motif: "compass" },
    releases: [
      {
        key: "hardcover", edition: "Hardcover · 1st edition", displayName: `${amberTitle} · Hardcover`,
        formats: ["HARDCOVER"], identifier: ["ISBN_13", amberIsbn], location: "living",
        notes: "Signed first printing", condition: "GOOD", publisher: "Meridian House",
      },
      { key: "ebook", edition: "Ebook", formats: ["EBOOK"], provider: "Kobo" },
    ],
  },
  harbor: {
    title: "Glass Harbor", type: "FILM", year: 2021, creator: "Tomas Lind", role: "DIRECTOR",
    art: { title: ["Glass", "Harbor"], size: 98, colors: ["#8e4c3a", "#4d262b", "#ffe2ba", "#edaf75"], motif: "lighthouse" },
    releases: [{
      key: "combo", edition: "4K UHD + Blu-ray + Digital Collector’s Combo",
      formats: ["UHD_4K_BLURAY", "BLU_RAY", "DIGITAL_VIDEO_LICENSE"],
      identifier: ["UPC_A", "012345678905"], location: "media",
    }],
  },
  station: {
    title: "Northbound Station", type: "TV_SERIES", year: 2020, creator: "Hana Sato", role: "CREATOR",
    art: { title: ["Northbound", "Station"], size: 74, colors: ["#444d73", "#202840", "#f1e6cf", "#d6b684"], motif: "station" },
    releases: [{
      key: "boxSet", edition: "Complete Series Box Set", formats: ["BLU_RAY"], location: "media",
      coverage: [1, 2, 3, 0].map((season) => ({
        season_number: season, coverage_status: season === 0 ? "UNKNOWN" : "COMPLETE", verified: season !== 0,
      })),
    }],
  },
  salt: {
    title: "Salt & Cedar", type: "BOOK", year: 2024, creator: "Nadia Okafor", role: "AUTHOR",
    art: { title: ["Salt &", "Cedar"], size: 94, colors: ["#3c583e", "#1b342c", "#f4edcf", "#bcbd7d"], motif: "cedar" },
    releases: [{
      key: "paperback", edition: "Trade Paperback", formats: ["PAPERBACK"],
      identifier: ["ISBN_13", "9780000000200"], location: "nightstand",
    }],
  },
  ferry: {
    title: "Night Ferry", type: "BOOK", year: 2019, creator: "Owen Brooks", role: "AUTHOR",
    art: { title: ["Night Ferry"], size: 83, colors: ["#183851", "#0e1f36", "#ebdfd3", "#a7c6d1"], motif: "ferry" },
    releases: [{
      key: "paperback", edition: "Paperback", formats: ["PAPERBACK"],
      identifier: ["ISBN_13", "9780000000309"], location: "study",
    }],
  },
  foundry: {
    title: "The Winter Foundry", type: "FILM", year: 2018, creator: "Elena Rossi", role: "DIRECTOR",
    art: { title: ["The Winter", "Foundry"], size: 75, colors: ["#554252", "#261f30", "#f2dbd1", "#df9f94"], motif: "foundry" },
    releases: [{
      key: "bluray", edition: "Restored Collector’s Edition Blu-ray", formats: ["BLU_RAY"], location: "media",
    }],
  },
  pacific: {
    title: "Pacific Atlas", type: "BOOK", year: 2022, creator: "Kenji Mori", role: "AUTHOR",
    art: { title: ["Pacific", "Atlas"], size: 96, colors: ["#ead5ad", "#b98d5d", "#302d2a", "#613f36"], motif: "atlas", imprint: "CARTOGRAPHIC EDITION" },
    releases: [{
      key: "hardcover", edition: "Oversized Linen Hardcover", formats: ["HARDCOVER"], location: "living",
    }],
  },
  tidewater: {
    title: "Tidewater Chronicles", type: "BOOK", year: 2025, creator: "Rowan Hale", role: "AUTHOR",
    releases: [],
  },
};

const coverCount = Object.values(catalog).filter((work) => work.art).length;
const devices = {
  desktop: { viewport: { width: 1280, height: 800 } },
  phone: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
};
const themes = ["dark", "light"];

async function selectPorts() {
  // Hold both listeners until both ports have been assigned so they cannot be the same.
  const listeners = [net.createServer(), net.createServer()];
  try {
    const ports = [];
    for (const listener of listeners) {
      await new Promise((resolve, reject) => {
        listener.once("error", reject);
        listener.listen(0, loopback, resolve);
      });
      ports.push(listener.address().port);
    }
    return ports;
  } finally {
    await Promise.all(listeners.filter((listener) => listener.listening)
      .map((listener) => new Promise((resolve) => listener.close(resolve))));
  }
}

function run(command, args, { cwd, env, input } = {}) {
  const result = spawnSync(command, args, {
    cwd, env, input,
    stdio: [input === undefined ? "ignore" : "pipe", "inherit", "inherit"],
    timeout: 120_000,
  });
  if (result.error) throw new Error(`${command}: ${result.error.message}`);
  if (result.status !== 0) throw new Error(`${command} ${args[0]} failed (${result.signal ?? result.status}).`);
}

function startServer(command, args, options) {
  // uv and pnpm can have their own children. Give each server a POSIX process group.
  const child = spawn(command, args, { ...options, detached: true, stdio: ["ignore", "inherit", "inherit"] });
  const state = { child, exit: null };
  state.done = new Promise((resolve) => {
    const finish = (reason) => {
      state.exit = reason;
      resolve();
    };
    child.once("error", (error) => finish(error.message));
    child.once("exit", (code, signal) => finish(`exited with ${signal ?? code}`));
  });
  return state;
}

async function stopServer({ child, done }) {
  if (child.pid === undefined) return;
  function signalGroup(signal) {
    try {
      process.kill(-child.pid, signal);
      return true;
    } catch (error) {
      if (error.code !== "ESRCH" && error.code !== "EPERM") throw error;
      return false;
    }
  }
  if (signalGroup("SIGTERM")) {
    const deadline = Date.now() + 3_000;
    while (Date.now() < deadline && signalGroup(0)) await delay(50);
    // The wrapper can exit before its server, so check the entire process group.
    signalGroup("SIGKILL");
  }
  await done;
}

async function waitUntil(label, check, signal, timeout = 45_000) {
  const deadline = Date.now() + timeout;
  do {
    signal.throwIfAborted();
    if (await check()) return;
    await delay(200, undefined, { signal });
  } while (Date.now() < deadline);
  throw new Error(`Timed out waiting for ${label}.`);
}

function waitForServer(url, server, signal) {
  return waitUntil(url, async () => {
    if (server.exit !== null) throw new Error(`${url}: ${server.exit}`);
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1_000), redirect: "manual" });
      await response.body?.cancel();
      return response.status === 200;
    } catch {
      return false;
    }
  }, signal);
}

async function api(client, route, status = 200, options = {}) {
  const label = `${options.method ?? "GET"} ${route}`;
  let response;
  try {
    response = await client.fetch(`/api/v1${route}`, { maxRedirects: 0, ...options });
  } catch {
    // Playwright transport errors can print Authorization and session headers.
    throw new Error(`${label} failed before receiving a response.`);
  }
  try {
    if (response.status() !== status) {
      // Only surface the error code. Login and token responses can contain secrets.
      const body = await response.json().catch(() => null);
      const code = body?.error?.code;
      const suffix = typeof code === "string" && /^[A-Z_]+$/.test(code) ? ` (${code})` : "";
      throw new Error(`${label} returned ${response.status()}${suffix}. Expected ${status}.`);
    }
    return await response.json().catch(() => {
      throw new Error(`${label} returned invalid JSON.`);
    });
  } finally {
    await response.dispose();
  }
}

async function seedCatalog(client, request, webOrigin, password, covers, signal) {
  const auth = await api(client, "/auth/login", 200, {
    method: "POST", data: { username: "maya", password },
  });
  const headers = { "X-CSRF-Token": auth.csrf_token };
  const post = (route, data, { idempotent = true } = {}) => api(client, route, 201, {
    method: "POST", data, headers: idempotent ? { ...headers, "Idempotency-Key": randomUUID() } : headers,
  });
  const settings = await api(client, "/settings");
  assert.equal(settings.base_url.value, webOrigin, "The admin shell must see the preview origin as its base URL.");

  const maya = auth.user.person_id;
  assert.ok(maya, "create-admin must link Maya's person.");
  const { id: devon } = await post("/people", { display_name: "Devon Park" });
  await post("/people", { display_name: "Leo Lin" });
  const locationIds = {};
  for (const [key, name] of Object.entries(locations)) {
    locationIds[key] = (await post("/locations", { name })).id;
  }
  const providerIds = {};
  for (const label of ["Kobo", "Apple TV"]) {
    providerIds[label] = (await post("/digital-providers", { kind: "STOREFRONT", label })).id;
  }

  const works = {};
  // Put the signature titles first on Home's reverse-chronological shelf.
  for (const [key, work] of Object.entries(catalog).reverse()) {
    signal.throwIfAborted();
    const { id } = await post("/works", {
      title: work.title, type: work.type, original_year: work.year,
      creators: [{ name: work.creator, role: work.role }], description: work.description,
      metadata_state: "VERIFIED",
    });
    works[key] = { id, releases: {} };
    for (const release of work.releases) {
      const [scheme, value] = release.identifier ?? [];
      const created = await post("/releases", {
        contents: [{
          work_id: id,
          ...(release.coverage && { all_seasons_known: true, season_coverage: release.coverage }),
        }],
        display_name: release.displayName, edition_name: release.edition,
        publisher_or_studio: release.publisher, metadata_state: "VERIFIED",
        formats: release.formats.map((code) => ({ code })),
        ...(scheme && { identifiers: [{ scheme, value }] }),
      });
      const holding = await post("/holdings", {
        release_id: created.id,
        ownership_kind: release.provider ? "STOREFRONT_ENTITLEMENT" : "PHYSICAL",
        digital_provider_id: providerIds[release.provider],
        location_id: locationIds[release.location],
        notes: release.notes, condition: release.condition,
      });
      works[key].releases[release.key] = { id: created.id, holdingId: holding.id };
    }
  }

  const pendingCovers = new Set();
  for (const [key, buffer] of covers) {
    const workId = works[key].id;
    await api(client, "/images", 201, {
      method: "POST",
      headers: { ...headers, "Idempotency-Key": randomUUID() },
      multipart: {
        work_id: workId, role: "COVER", is_primary: "true",
        file: { name: `${key}.png`, mimeType: "image/png", buffer },
      },
    });
    pendingCovers.add(workId);
  }

  const now = Date.now();
  const daysAgo = (days) => new Date(now - days * 86_400_000).toISOString().slice(0, 10);
  const activity = (person_id, work, state, extra) => post("/activity-sessions", {
    person_id, work_id: works[work].id, state, ...extra,
  });
  const amberHardcover = works.amber.releases.hardcover;
  await activity(maya, "amber", "READING", { holding_id: amberHardcover.holdingId, started_on: daysAgo(5) });
  await activity(maya, "station", "WATCHING", { holding_id: works.station.releases.boxSet.holdingId, started_on: daysAgo(9) });
  await activity(maya, "salt", "WANT_TO_READ");
  await activity(maya, "harbor", "PLAN_TO_WATCH");
  // The REST session model supports separate dates for rereads. It has no rating or notes fields.
  const ferry = { holding_id: works.ferry.releases.paperback.holdingId };
  await activity(maya, "ferry", "COMPLETED", { ...ferry, started_on: "2021-10-02", completed_on: "2021-10-16" });
  await activity(maya, "ferry", "COMPLETED", { ...ferry, started_on: "2025-09-03", completed_on: "2025-09-11" });
  await activity(maya, "tidewater", "COMPLETED", { started_on: daysAgo(20), completed_on: daysAgo(0) });
  await activity(devon, "salt", "READING", { holding_id: works.salt.releases.paperback.holdingId, started_on: daysAgo(3) });
  await activity(devon, "amber", "COMPLETED", { holding_id: amberHardcover.holdingId, started_on: daysAgo(40), completed_on: daysAgo(24) });
  await activity(devon, "foundry", "WATCHING", { holding_id: works.foundry.releases.bluray.holdingId, started_on: daysAgo(2) });

  const release = await api(client, `/releases/${amberHardcover.id}`);
  const { token } = await post("/agent-tokens", {
    name: "catalog-helper", sponsor_user_id: auth.user.id, scopes: ["catalog:read", "proposals:write"],
  }, { idempotent: false });
  assert.ok(token?.startsWith("slp_"), "Agent issuance must return a token.");
  const agent = await request.newContext({ baseURL: webOrigin, timeout: 10_000 });
  let proposal;
  try {
    proposal = await api(agent, "/proposals", 201, {
      method: "POST", headers: { Authorization: `Bearer ${token}`, "Idempotency-Key": randomUUID() },
      data: {
        rationale,
        confidence_category: "EXACT_IDENTIFIER",
        evidence: { identifiers: [{ scheme: "ISBN_13", value: amberIsbn }], notes: evidenceNote },
        operations: [{
          command: "UpdateRelease", target_entity_type: "release", target_id: release.id,
          expected_revision: release.revision,
          payload: { edition_name: editionProposal, publisher_or_studio: "Meridian Press" },
        }],
      },
    });
  } finally {
    await agent.dispose();
  }
  assert.equal(proposal.status, "PENDING");

  await waitUntil("320px and 1200px cover variants", async () => {
    for (const id of pendingCovers) {
      const { images } = await api(client, `/works/${id}`);
      const variants = new Set(images.items[0]?.variants.map(({ size }) => size));
      if (variants.has(320) && variants.has(1200)) pendingCovers.delete(id);
    }
    return pendingCovers.size === 0;
  }, signal, 60_000);
  return { amberId: works.amber.id, mayaId: maya, proposalId: proposal.id };
}

const fan = (count, draw) => Array.from({ length: count }, (_, i) => draw(i)).join("");
const motifs = {
  compass: `
    ${fan(12, (i) => `<path d="M55 ${638 + i * 11} Q185 ${526 + i * 15} 308 ${624 + i * 10} T545 ${610 + i * 12}"/>`)}
    <circle cx="300" cy="567" r="113"/><circle cx="300" cy="567" r="90" stroke-dasharray="2 6"/>
    ${fan(16, (i) => `<path d="M300 445v14" transform="rotate(${i * 22.5} 300 567)"/>`)}
    <path d="M300 463 319 548 404 567 319 586 300 671 281 586 196 567 281 548Z"/>
    <path d="M300 463v104l-19-19ZM404 567H300l19-19ZM300 671V567l19 19ZM196 567h104l-19 19Z" fill="currentColor"/>
    <circle cx="300" cy="567" r="11" fill="currentColor"/>`,
  lighthouse: `
    <circle cx="304" cy="541" r="126" fill="currentColor" opacity=".13"/>
    <path d="M304 490 544 439 544 487Z" fill="currentColor" opacity=".45"/>
    <path d="M288 618 297 508h18l13 110M290 503h31v-18h-31ZM286 484l20-15 19 15Z" fill="currentColor"/>
    <path d="M56 630 148 614 213 626 278 607 345 619 422 603 543 631" stroke-width="4"/>
    ${fan(11, (i) => `<path d="M${62 + (i % 3) * 30} ${648 + i * 12}q110 -22 207 0t${230 - (i % 4) * 25} 0"/>`)}`,
  station: `
    ${fan(6, (i) => `<path d="M${81 + i * 28} 725V${572 + i * 6}a${219 - i * 28} ${158 - i * 15} 0 0 1 ${438 - i * 56} 0V725"/>`)}
    <path d="M112 770 287 581M487 770 312 581M201 770 291 581M397 770 307 581"/>
    ${fan(9, (i) => `<path d="M${265 - i * 17} ${606 + i * i * 2.5}H${335 + i * 17}"/>`)}
    <circle cx="300" cy="534" r="24"/><path d="M300 520v15l10 5"/>`,
  cedar: `
    <circle cx="385" cy="520" r="66" fill="currentColor" opacity=".24"/>
    ${[[165, 602, 0.69], [251, 570, 1], [361, 596, 0.76], [445, 635, 0.5]].map(([x, y, scale]) =>
      `<g transform="translate(${x} ${y}) scale(${scale})"><path d="M0 -138v292"/>${fan(9, (i) =>
        `<path d="M${-24 - i * 6} ${-63 + i * 20}Q-15 ${-88 + i * 20} 0 ${-117 + i * 20}Q16 ${-90 + i * 20} ${24 + i * 6} ${-63 + i * 20}"/>`)}</g>`).join("")}
    ${fan(5, (i) => `<path d="M59 ${705 + i * 15}Q172 ${683 + i * 19} 300 ${715 + i * 12}T540 ${705 + i * 15}"/>`)}`,
  ferry: `
    <circle cx="355" cy="515" r="74" fill="currentColor" opacity=".8"/>
    <path d="M124 632h270l-48 25H159Z M186 627v-21h42v-20h78l32 41Z" fill="currentColor"/>
    <path d="M263 588v-47m0 8h40m-120 56h-38" stroke-width="4"/>
    ${fan(12, (i) => `<path d="M${64 + i * 10} ${671 + i * 8}Q252 ${689 + i * 5} ${528 - i * 5} ${653 + i * 10}"/>`)}`,
  foundry: `
    <circle cx="377" cy="551" r="102" fill="currentColor" opacity=".24"/>
    <path d="M93 714v-89l102-64v62l110-64v64l90-57v147ZM411 705V476h33v229" stroke-width="4"/>
    ${fan(6, (i) => `<rect x="${116 + i * 43}" y="657" width="24" height="33"/><path d="M${128 + i * 43} 657v33"/>`)}
    <path d="M58 714h484M58 727h484M58 740h484M427 468c-77-8-45-43-145-40M433 453c-64-12-34-42-123-48"/>`,
  atlas: `
    <ellipse cx="300" cy="580" rx="180" ry="145"/>
    ${fan(7, (i) => `<ellipse cx="300" cy="580" rx="${24 + i * 24}" ry="145"/><path d="M${125 + Math.abs(i - 3) * 9} ${580 + (i - 3) * 39}h${350 - Math.abs(i - 3) * 18}"/>`)}
    <path d="M153 548 190 521 233 527 260 551 249 577 271 609 260 648 223 635 212 603 177 578ZM355 501 396 506 435 550 409 569 428 598 398 627 362 613 343 582 363 553 336 531Z" fill="currentColor" opacity=".35"/>
    <path d="M142 606q144 -122 311 -50" stroke-width="3" stroke-dasharray="3 8"/>`,
};

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function coverSvg(work) {
  const { title, size, colors: [background, shadow, ink, line], motif, imprint } = work.art;
  const type = imprint ?? { BOOK: "A NOVEL", FILM: "CINEMA", TV_SERIES: "COMPLETE SERIES" }[work.type];
  return `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="900" viewBox="0 0 600 900">
    <defs>
      <linearGradient id="cloth" x2="1" y2="1" gradientUnits="objectBoundingBox">
        <stop stop-color="${background}"/><stop offset="1" stop-color="${shadow}"/>
      </linearGradient>
      <linearGradient id="fold">
        <stop stop-color="#000" stop-opacity=".45"/><stop offset=".58" stop-color="#fff" stop-opacity=".09"/>
        <stop offset="1" stop-color="#000" stop-opacity=".38"/>
      </linearGradient>
      <pattern id="weave" width="6" height="6" patternUnits="userSpaceOnUse">
        <path d="M0 1h6M0 4h6" stroke="#fff" opacity=".04"/>
        <path d="M1 0v6M4 0v6" stroke="#000" opacity=".08"/>
      </pattern>
    </defs>
    <path fill="url(#cloth)" d="M0 0h600v900H0z"/>
    <path fill="url(#weave)" d="M0 0h600v900H0z"/>
    <path fill="url(#fold)" d="M0 0h25v900H0z"/>
    <path d="M25 0v900" stroke="${ink}" opacity=".2"/>
    <g fill="none" stroke="${line}">
      <rect x="45" y="32" width="524" height="836" opacity=".8"/>
      <rect x="51" y="38" width="512" height="824" opacity=".42"/>
      <path d="M210 158h194m-194 632h194" opacity=".65"/>
      <path d="M65 69V52h17m450 0h17v17M65 831v17h17m450 0h17v-17" stroke-width="2"/>
    </g>
    <g fill="${ink}" text-anchor="middle">
      <text x="307" y="113" font-family="Georgia, serif" font-size="22" letter-spacing="5">${escapeHtml(work.creator.toUpperCase())}</text>
      <text x="307" y="${title.length === 1 ? 329 : 286}" font-family="Georgia, 'Times New Roman', serif" font-size="${size}">
        ${title.map((word, i) => `<tspan x="307" dy="${i ? 0.99 * size : 0}">${escapeHtml(word)}</tspan>`).join("")}
      </text>
      <text x="307" y="830" font-family="Georgia, serif" font-size="18" letter-spacing="3">${type} · ${work.year}</text>
    </g>
    <g fill="none" stroke="currentColor" color="${line}" stroke-width="1.6" stroke-linejoin="round" opacity=".86">
      ${motifs[motif]}
    </g>
  </svg>`;
}

async function renderArtwork(chromium, tempDir) {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ viewport: { width: 600, height: 900 }, deviceScaleFactor: 1 });
    await context.route("**/*", (route) => route.abort());
    const page = await context.newPage();
    const covers = new Map();
    for (const [key, work] of Object.entries(catalog)) {
      if (!work.art) continue;
      await page.setContent(`<!doctype html><style>body{margin:0}svg{display:block}</style>${coverSvg(work)}`);
      await page.evaluate(() => document.fonts.ready.then(() => undefined));
      covers.set(key, await page.screenshot({ animations: "disabled" }));
    }

    // A repeatable local camera frame, with no machine-readable code to race the typed lookup.
    await page.setViewportSize({ width: 640, height: 480 });
    const coverData = covers.get("amber").toString("base64");
    const frame = path.join(tempDir, "camera.png");
    await page.setContent(`<!doctype html>
      <style>
        body { margin: 0; height: 100vh; overflow: hidden;
          background: radial-gradient(ellipse at 37% 29%, #be9d76, transparent 63%),
            repeating-linear-gradient(94deg, #6a4b3b30 0 1px, transparent 1px 7px), #775946; }
        img { position: absolute; width: 278px; top: 38px; left: 187px;
          border-radius: 3px 7px 7px 3px; transform: rotate(-14deg) skewY(3deg);
          box-shadow: 6px 7px 0 #c8b395, 9px 11px 0 #243b38, 18px 24px 32px #261711a0; }
        body::after { content: ""; position: absolute; inset: 0;
          background: linear-gradient(145deg, #ffe9cb28 0 20%, transparent 47%, #26171150); }
      </style>
      <img alt="" src="data:image/png;base64,${coverData}">`);
    await page.locator("img").evaluate((image) => image.decode());
    await page.screenshot({ path: frame });
    const camera = path.join(tempDir, "camera.y4m");
    run(python, ["-c", cameraVideo, frame, camera]);
    return { covers, camera };
  } finally {
    await browser.close();
  }
}

const cameraVideo = `
import sys
from PIL import Image

with Image.open(sys.argv[1]) as image:
    width, height = image.size
    y, cb, cr = image.convert("YCbCr").split()
size = (width // 2, height // 2)
frame = b"FRAME\\n" + y.tobytes() + b"".join(
    channel.resize(size, Image.Resampling.BOX).tobytes() for channel in (cb, cr)
)
with open(sys.argv[2], "wb") as video:
    video.write(f"YUV4MPEG2 W{width} H{height} F15:1 Ip A1:1 C420jpeg\\n".encode("ascii"))
    for _ in range(15):
        video.write(frame)
`;

const encodeScreenshots = `
from pathlib import Path
import sys
from PIL import Image

directory = Path(sys.argv[1])
for name in sys.argv[2:]:
    with Image.open(directory / f"{name}.png") as source:
        assert source.size == ((2560, 1600) if "-desktop-" in name else (780, 1688)), name
        image = source.convert("RGB")
        if "-desktop-" in name:
            image = image.resize((1920, 1200), Image.Resampling.LANCZOS)
        image.save(directory / f"{name}.webp", format="WEBP", quality=88, method=6)
`;

async function waitForImages(page) {
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  // Force lazy covers in the lower rows and horizontally scrollable shelves to load too.
  const images = page.locator("img:visible");
  await images.evaluateAll((nodes) => {
    for (const node of nodes) node.loading = "eager";
  });
  await page.waitForFunction(() => [...document.images].every((img) => (
    img.getClientRects().length === 0 || (img.complete && img.naturalWidth > 0)
  )));
  await images.evaluateAll((nodes) => Promise.all(nodes.map((node) => node.decode())));
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

function screenSetup(expect, { amberId, mayaId, proposalId }) {
  return [
    {
      name: "home", route: "/",
      async ready(page) {
        const main = page.locator("main");
        await expect(main.getByRole("link", { name: "Owned 7", exact: true })).toBeVisible();
        await expect(main.getByRole("link", { name: "In progress 2", exact: true })).toBeVisible();
        await expect(main.getByRole("link", { name: /^Done in \d{4} 1$/ })).toBeVisible();
        await expect(main.getByRole("link", { name: "1 waiting for review" })).toBeVisible();
        const current = main.getByRole("region", { name: "Continue reading & watching" });
        await expect(current.getByRole("listitem")).toHaveCount(2);
        await expect(current.locator("img")).toHaveCount(2);
        await expect(main.getByRole("region", { name: "Recently added" }).locator("img")).toHaveCount(coverCount);
        await expect(main.getByRole("region", { name: "Up next" }).locator("img")).toHaveCount(2);
      },
    },
    {
      name: "library", route: "/library",
      async ready(page) {
        const works = page.getByRole("list", { name: "Works" });
        await expect(works.getByRole("listitem")).toHaveCount(Object.keys(catalog).length);
        await expect(works.locator("img")).toHaveCount(coverCount);
      },
    },
    {
      name: "work", route: `/works/${amberId}`,
      async ready(page) {
        await expect(page.getByRole("heading", { name: amberTitle, exact: true })).toBeVisible();
        await expect(page.locator("article header img")).toBeVisible();
        await expect(page.getByRole("tab", { name: "Overview", selected: true })).toBeVisible();
        await expect(page.getByRole("heading", { name: "Ownership & shelves" })).toBeVisible();
        await expect(page.getByRole("heading", { name: "Reading", exact: true })).toBeVisible();
      },
    },
    {
      name: "scan", route: "/scan",
      async ready(page) {
        await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeEnabled();
        await page.waitForFunction(() => {
          const video = document.querySelector('video[aria-label="Camera preview"]');
          return video?.videoWidth > 0 && video.srcObject?.getVideoTracks().some((track) => track.readyState === "live");
        });
        await page.getByRole("button", { name: "Enter code", expanded: false }).click();
        await page.getByRole("textbox", { name: "Enter code" }).fill(amberIsbn);
        await page.getByRole("button", { name: "Look up", exact: true }).click();
        const result = page.getByRole("dialog", { name: "Scan result" });
        await expect(result.getByTestId("state-owned")).toContainText(amberTitle);
        await expect(result.getByRole("button", { name: "Add another copy" })).toBeVisible();
      },
    },
    {
      name: "activity", route: `/activity?person=${mayaId}`,
      async ready(page) {
        const people = page.getByRole("group", { name: "Whose activity" });
        for (const name of ["Maya Lin", "Devon Park", "Leo Lin"]) {
          await expect(people.getByRole("button", { name, exact: true })).toBeVisible();
        }
        await expect(page.locator('dl[aria-label="Summary"] dd')).toHaveCount(3);
        await expect(page.getByRole("tab", { name: /In progress/, selected: true })).toBeVisible();
        const active = page.getByRole("list", { name: "In progress" });
        await expect(active.getByRole("listitem")).toHaveCount(2);
        await expect(active.locator("img")).toHaveCount(2);
      },
    },
    {
      name: "review", route: `/review/${proposalId}`,
      async ready(page, device) {
        const evidence = page.getByRole("region", { name: "Evidence" });
        await expect(evidence.getByText(evidenceNote, { exact: true })).toBeVisible();
        const changes = page.getByRole("table", { name: /Change \d+ fields/ });
        await expect(changes.getByText(editionProposal, { exact: true })).toBeVisible();
        await expect(changes.getByText("Meridian Press", { exact: true })).toBeVisible();
        const decisions = page.getByRole("group", { name: "Proposal decisions" });
        await expect(decisions.getByRole("button", { name: "Approve", exact: true })).toBeEnabled();
        await expect(decisions.getByRole("button", { name: "Reject", exact: true })).toBeEnabled();
        if (device === "phone") {
          // Frame the evidence and both field changes above the app's sticky decision controls.
          await evidence.evaluate((section) => window.scrollBy(0, section.getBoundingClientRect().top - 128));
        }
      },
    },
  ];
}

async function capture(browser, expect, storageState, webOrigin, seeded, tempDir, signal) {
  const names = [];
  const screens = screenSetup(expect, seeded);
  for (const [device, options] of Object.entries(devices)) {
    for (const theme of themes) {
      const context = await browser.newContext({
        ...options, storageState, baseURL: webOrigin, deviceScaleFactor: 2, colorScheme: theme,
        reducedMotion: "reduce", locale: "en-US", timezoneId: "UTC", serviceWorkers: "block",
      });
      try {
        await context.route("**/*", (route) => route.request().url().startsWith(`${webOrigin}/`)
          ? route.continue()
          : route.abort());
        await context.grantPermissions(["camera"], { origin: webOrigin });
        await context.addInitScript(({ theme }) => {
          localStorage.setItem("slipcase.display.v1", JSON.stringify({
            theme, accent: "teal", libraryView: "cozy", sidebarCollapsed: false,
          }));
        }, { theme });
        const page = await context.newPage();
        page.setDefaultTimeout(15_000);
        for (const { name, route, ready } of screens) {
          signal.throwIfAborted();
          const filename = `${name}-${device}-${theme}`;
          console.log(`Capturing ${filename}`);
          const response = await page.goto(route, { waitUntil: "domcontentloaded" });
          assert.ok(response?.ok(), `Could not open ${route}.`);
          const html = page.locator("html");
          await expect(html).toHaveAttribute("data-theme", theme);
          await expect(html).toHaveAttribute("data-accent", "teal");
          await ready(page, device);
          await waitForImages(page);
          await expect(page.getByText(/No base URL is configured yet/)).toHaveCount(0);
          await page.screenshot({
            path: path.join(tempDir, `${filename}.png`),
            animations: "disabled", caret: "hide", scale: "device",
          });
          names.push(filename);
        }
      } finally {
        await context.close();
      }
    }
  }
  return names;
}

function publish(tempDir, names) {
  assert.equal(names.length, 24, "Expected six screens in two sizes and two themes.");
  run(python, ["-c", encodeScreenshots, tempDir, ...names]);
  mkdirSync(output, { recursive: true });
  for (const name of names) {
    const dest = path.join(output, `${name}.webp`);
    const staging = `${dest}.${randomUUID()}.tmp`;
    try {
      copyFileSync(path.join(tempDir, `${name}.webp`), staging);
      renameSync(staging, dest);
    } finally {
      rmSync(staging, { force: true });
    }
  }
}

async function main() {
  if (!existsSync(path.join(frontend, "dist", "index.html"))) {
    throw new Error("Missing frontend/dist/index.html. Run pnpm --dir frontend build, then rerun this script.");
  }
  if (!existsSync(python)) throw new Error("Missing backend/.venv/bin/python. Run (cd backend && uv sync) first.");
  const requireFrontend = createRequire(new URL("../../frontend/package.json", import.meta.url));
  if (!existsSync(path.join(frontend, "node_modules", "@playwright", "test"))) {
    throw new Error("Missing frontend Playwright dependency. Run pnpm --dir frontend install.");
  }
  const { chromium, expect, request } = requireFrontend("@playwright/test");
  const tempDir = mkdtempSync(path.join(os.tmpdir(), "slipcase-shots-"));
  const stop = new AbortController();
  const interrupt = () => stop.abort(new Error("Screenshot capture interrupted."));
  const servers = [];
  let browser;
  let client;
  process.once("SIGINT", interrupt);
  process.once("SIGTERM", interrupt);
  try {
    const [backendPort, webPort] = await selectPorts();
    const backendOrigin = `http://${loopback}:${backendPort}`;
    const webOrigin = `http://${loopback}:${webPort}`;
    const backupDir = path.join(tempDir, "backups");
    mkdirSync(backupDir);
    const env = {
      ...process.env,
      DATA_DIR: tempDir, BACKUP_DIR: backupDir, BACKUP_SCHEDULE: "off",
      PORT: String(backendPort), BASE_URL: webOrigin, TZ: "UTC",
      PROVIDERS_ENABLED: "none", PROVIDERS_OFFLINE: "true", AI_ENABLED: "false",
      TLS_CERT_FILE: "", TLS_KEY_FILE: "", JOBS_ENABLED: "true",
      UV_PROJECT_ENVIRONMENT: path.dirname(path.dirname(python)), UV_OFFLINE: "1",
    };
    const password = randomBytes(24).toString("base64url");
    run("uv", ["run", "slipcase-admin", "migrate"], { cwd: backend, env });
    run("uv", ["run", "slipcase-admin", "create-admin", "--username", "maya", "--display-name", "Maya Lin", "--password-stdin"], {
      cwd: backend, env, input: `${password}\n`,
    });
    stop.signal.throwIfAborted();
    const apiServer = startServer("uv", ["run", "python", "-m", "slipcase"], { cwd: backend, env });
    servers.push(apiServer);
    await waitForServer(`${backendOrigin}/readyz`, apiServer, stop.signal);
    const web = startServer("pnpm", ["exec", "vite", "preview", "--host", loopback, "--port", String(webPort), "--strictPort"], {
      cwd: frontend, env: { ...process.env, BACKEND_URL: backendOrigin },
    });
    servers.push(web);
    await waitForServer(`${webOrigin}/`, web, stop.signal);

    const { covers, camera } = await renderArtwork(chromium, tempDir);
    client = await request.newContext({ baseURL: webOrigin, timeout: 10_000, extraHTTPHeaders: { Origin: webOrigin } });
    console.log("Seeding the fictional household and waiting for cover variants.");
    const seeded = await seedCatalog(client, request, webOrigin, password, covers, stop.signal);
    const storageState = await client.storageState();
    browser = await chromium.launch({
      args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", `--use-file-for-fake-video-capture=${camera}`],
    });
    const names = await capture(browser, expect.configure({ timeout: 15_000 }), storageState, webOrigin, seeded, tempDir, stop.signal);
    stop.signal.throwIfAborted();
    publish(tempDir, names);
    console.log(`Wrote ${names.length} WebP screenshots to ${output}`);
  } finally {
    const cleanup = await Promise.allSettled([
      browser?.close(),
      client?.dispose(),
      ...servers.map(stopServer),
    ]);
    process.removeListener("SIGINT", interrupt);
    process.removeListener("SIGTERM", interrupt);
    rmSync(tempDir, { recursive: true, force: true });
    for (const result of cleanup) {
      if (result.status === "rejected") console.error(`Screenshot cleanup: ${result.reason.message}`);
    }
  }
}

main().catch((error) => {
  console.error(`Screenshot capture failed: ${error.message}`);
  process.exitCode = 1;
});
