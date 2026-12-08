// Illustrative household records. An identifier is always a release attribute.
export interface DemoRelease {
  name: string;
  identifier?: string;
  formats: readonly string[];
  coverage?: readonly string[];
}

export interface ModelDemo {
  label: string;
  title: string;
  kind: string;
  year: string;
  credit: string;
  releases: readonly DemoRelease[];
  holdings: readonly { release: number; kind: string; location: string; conditionNote?: string }[];
}

// The ISBN is the 1993 Putnam edition (catalog.communitylibrary.net/Record/49093).
// The combo pack's printed UPC is listed on target.com/p/-/A-53151525.
// The disc UPC in the scanner is a separate, unresolved sample.
export const models = {
  novel: {
    label: "Novel", title: "Without Remorse", kind: "BOOK", year: "1993", credit: "Tom Clancy",
    releases: [
      { name: "1993 Putnam Hardcover", identifier: "ISBN 978-0-399-13825-6", formats: ["HARDCOVER"] },
      { name: "Digital Edition", formats: ["EBOOK"] },
    ],
    holdings: [
      { release: 0, kind: "PHYSICAL", location: "Living Room › Shelf A", conditionNote: "Very Good" },
      { release: 1, kind: "OWNED_FILE", location: "Home NAS" },
    ],
  },
  combo_4k: {
    label: "4K combo", title: "Blade Runner 2049", kind: "FILM", year: "2017", credit: "Denis Villeneuve",
    releases: [{
      name: "4K UHD + Blu-ray Combo Pack", identifier: "UPC 883929571857",
      formats: ["UHD_4K_BLURAY ×1", "BLU_RAY ×1", "DIGITAL_VIDEO_LICENSE ×1"],
    }],
    holdings: [
      { release: 0, kind: "PHYSICAL", location: "Media Cabinet › Row 2" },
      { release: 0, kind: "STOREFRONT_ENTITLEMENT", location: "Movies Anywhere" },
    ],
  },
  tv_boxset: {
    label: "TV box set", title: "The Wire", kind: "TV_SERIES", year: "2002–2008", credit: "David Simon",
    releases: [{
      name: "Complete Series Blu-ray Box Set", formats: ["BLU_RAY ×20"],
      coverage: ["S1–S4 COMPLETE", "S5 COMPLETE", "Specials UNKNOWN"],
    }],
    holdings: [{ release: 0, kind: "PHYSICAL", location: "Media Cabinet › Box Sets" }],
  },
} as const satisfies Record<string, ModelDemo>;

export const samples = {
  isbn_book: {
    label: "Book ISBN", code: "9780399138256", scheme: "EAN-13 / ISBN-13",
    badge: "Open Library · candidate", title: "Without Remorse",
    detail: "Tom Clancy · 0 copies owned. Confirm the suggested book to add the first copy.",
    outcome: "First copy added to the preview shelf.",
  },
  mass_market_upc: {
    label: "Cover UPC", code: "076714006997", scheme: "UPC-A",
    badge: "TRY_INSIDE_ISBN", title: "Check inside the cover",
    detail: "A mass-market paperback can carry a retail UPC on the front. Look inside the cover for its ISBN barcode.",
  },
  bluray_upc: {
    label: "Disc UPC", code: "043396521308", scheme: "UPC-A",
    badge: "TMDB · title candidate", title: "Blade Runner 2049",
    detail: "Suggested from the entered title. Package barcode preserved. Edition and pressing remain unverified.",
    outcome: "Title confirmed in the preview. Pressing still unverified.",
  },
} as const;

export const mcpCall = {
  jsonrpc: "2.0", id: 1, method: "tools/call",
  params: {
    name: "catalog_propose_change",
    arguments: {
      operations: [{
        command: "UpdateRelease", target_entity_type: "release",
        target_id: "a41e0000-0000-4000-8000-000000000001", expected_revision: 3,
        payload: { edition_name: "Criterion 4K Restoration" },
      }],
      rationale: "Please check the edition on the package.",
      idempotency_key: "preview-edition-review",
    },
  },
} as const;

const releaseUpdate = mcpCall.params.arguments.operations[0];

export const transports = {
  mcp: {
    label: "MCP", token: "slp_9k2m4x8p1q7r_…", scopes: "catalog:read, proposals:write",
    request: [
      `tool     ${mcpCall.params.name}`,
      `command  ${releaseUpdate.command}`,
      `release  ${releaseUpdate.target_id.slice(0, 8)}… · rev ${releaseUpdate.expected_revision}`,
      `edition  "${releaseUpdate.payload.edition_name}"`,
    ].join("\n"),
    response: "201 Created", origin: "DIRECT",
  },
  cli: {
    label: "CLI", token: "slp_3a6c9e2g5j8m_…", scopes: "catalog:read, catalog:write, proposals:write",
    request: "slipcasectl scan add 043396521308 --file entry.json --review-fallback proposal",
    response: "202 Accepted", origin: "REVIEW_FALLBACK",
  },
} as const;

// The sample CLI entry contains the proposed edition_name. Direct MCP edits use
// UpdateRelease, whereas scan add submits CommitIntake through review fallback.
export const proposal = {
  id: "6a0d0000-0000-4000-8000-000000000001",
  sponsor: "maya",
  field: "release.edition_name", before: "null", after: mcpCall.params.arguments.operations[0].payload.edition_name,
  reasons: { mcp: "USER_CONFIRMED_FIELD_CHANGE", cli: "UNVERIFIED_RELEASE_MAPPING" },
  approved: "Maya approved the edition. The Pipeline committed the change and its AuditEvent in one transaction.",
  rejected: "Maya rejected the proposal. The audit records her decision. The edition field stays empty.",
} as const;

export const people = {
  maya: { name: "Maya", role: "Admin", sessions: [
    { title: "Without Remorse", status: "Completed", context: "2nd read (Reread)", active: false, owned: true },
    { title: "A Wizard of Earthsea", status: "Reading", context: "Home shelf", active: true, owned: true },
  ] },
  devon: { name: "Devon", role: "Editor", sessions: [
    { title: "The Wire", status: "Watching", context: "Series in progress", active: true, owned: true },
    { title: "The Left Hand of Darkness", status: "Completed", context: "Library loan · Not currently owned", active: false, owned: false },
  ] },
  leo: { name: "Leo", role: "Child profile · No login required", sessions: [
    { title: "The Wild Robot", status: "Reading", context: "Logged by a parent", active: true, owned: true },
  ] },
} as const;

export const filters = { all: "All", active: "Active", unowned: "Unowned" } as const;

export const commands = {
  status: { label: "Status", command: "slipcase status", detail: "Inspect the running Compose service and its health." },
  backup: { label: "Backup", command: "slipcase backup", detail: "Archive the database, images, manifest and catalog export together." },
  restore: { label: "Restore", command: "slipcase restore archive.zip --verify-only", detail: "Check the archive manifest and checksums. The live generation stays in service." },
  doctor: { label: "Doctor", command: "slipcase doctor", detail: "Run diagnostics on the local installation." },
} as const;

// Rounded from docs/performance.md, sequential loopback requests with providers off.
export const benchmark = {
  dataset: "10,000 Works / 20,000 Holdings", host: "Apple M1 Pro · native process",
  metrics: [
    { value: "6.7 ms", label: "p95 two-word FTS" }, { value: "3.9 ms", label: "p95 owned scan" },
    { value: "151 MB", label: "Idle RSS" }, { value: "0", label: "Household lock errors" },
  ],
  deployment: "SQLite WAL + FTS5 · One container · Default UID 65532",
} as const;
