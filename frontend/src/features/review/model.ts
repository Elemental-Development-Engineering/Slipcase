/**
 * Pure review logic (M6-06): which fields a person changed since a proposal was filed, which of
 * those conflict with it, and the choices a decision sends. No React, no fetch, so every rule here
 * is unit-tested (tests/review-model.test.ts).
 *
 * The rule the screen exists for: a human edit is never silently overwritten. A field a person
 * changed that the proposal also sets is a conflict, and approval is blocked until the reviewer
 * explicitly keeps the person's value or takes the proposed one. The page sends only those choices
 * (`resolutions`) and the revisions it showed (`seen_revisions`); the server applies the filed
 * operations against the records as they are, so no revision is computed here (contract 13.1 P8,
 * R3-01).
 */
import type { FieldDiff, OperationResolution, ProposalOperation, ProposalView, SeenRevision } from "@/lib/api/proposals";

export type Choice = "current" | "proposed";

export interface Draft {
  /** Per conflicting field (`fieldKey(seq, field)`): the reviewer's explicit choice. */
  choices: Record<string, Choice>;
  /** Per payload key (`fieldKey(seq, key)`): the reviewer's edited text for the proposed value. */
  edits: Record<string, string>;
}

export const emptyDraft = (): Draft => ({ choices: {}, edits: {} });

export const fieldKey = (seq: number, field: string): string => `${seq}:${field}`;

/** JSON with object keys sorted, so equality ignores key order (lists keep theirs). */
export function canonical(value: unknown): string {
  return JSON.stringify(value ?? null, (_k, v: unknown) => {
    if (v && typeof v === "object" && !Array.isArray(v)) {
      return Object.fromEntries(Object.entries(v as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
    }
    return v;
  });
}

export const sameValue = (a: unknown, b: unknown): boolean => canonical(a) === canonical(b);

const UPDATES = new Set(["UpdateWork", "UpdateRelease", "UpdateHolding"]);
export const isUpdate = (op: Pick<ProposalOperation, "command">): boolean => UPDATES.has(op.command);
/** The operation names an existing entity (update, identifier attach or delete). */
export const isTargeted = (op: Pick<ProposalOperation, "target_id">): boolean => op.target_id != null;

type BaseRevision = ProposalOperation["base_revisions"][number];

/** The base an operation's `expected_revision` is about: its target, or an identifier's owner. */
function targetBase(op: ProposalOperation): BaseRevision | undefined {
  if (!isTargeted(op)) return undefined;
  const own = op.base_revisions.find((b) => b.entity_type === op.target_entity_type && b.id === op.target_id);
  return own ?? (op.target_entity_type === "identifier" ? op.base_revisions[0] : undefined);
}

/** The record this operation edits moved since filing (so approving it as filed is a `409`). */
export function targetMoved(op: ProposalOperation): boolean {
  if (!isTargeted(op)) return false;
  const base = targetBase(op);
  return base ? base.current_revision !== base.revision : op.stale;
}

/** The record already has what this operation sets, so approving skips it (the view says so). */
export const alreadyApplied = (view: ProposalView, op: ProposalOperation): boolean => view.status === "PENDING" && op.already_applied;

export type MovedBase = ProposalView["moved_bases"][number];

/**
 * Records a change relies on without editing them (the edition a copy goes on) that moved since
 * filing: no field diff shows that, so approval needs the reviewer's explicit acknowledgement
 * (contract 13.5), sent as the revisions the reviewer saw.
 */
export const unacknowledged = (view: ProposalView): MovedBase[] => (view.status === "PENDING" ? view.moved_bases.filter((b) => b.needs_acknowledgement) : []);

/**
 * Records needing an acknowledgement that were deleted since filing (`current_revision` null).
 * No revision can name a record that is gone, so the server refuses every approval: the
 * reviewer can only reject (or, their own, withdraw) it (R2-06, R3-03).
 */
export const deletedBases = (view: ProposalView): MovedBase[] => unacknowledged(view).filter((b) => b.current_revision == null);

/**
 * Every base revision the page shows, as the reviewer saw it: approval `409`s if any has moved
 * since, and a base that moved since filing counts only when it is named here (contract 13.5).
 * A deleted base has no revision to name, so the server refuses approval (`deletedBases`).
 */
export function seenRevisions(view: ProposalView): SeenRevision[] {
  if (view.status !== "PENDING") return [];
  const seen = new Map<string, SeenRevision>();
  for (const op of view.operations) {
    for (const b of op.base_revisions) {
      const key = `${b.entity_type}:${b.id}`;
      // Only moved bases need naming (an unmoved one is checked at its filed revision anyway),
      // which keeps the body small for proposals that rely on many records (R4-01).
      if (b.current_revision == null || b.current_revision === b.revision || seen.has(key)) continue;
      seen.set(key, { entity_type: b.entity_type as SeenRevision["entity_type"], id: b.id, revision: b.current_revision });
    }
  }
  return [...seen.values()];
}

const ENTITY_LABELS: Record<string, string> = { work: "title", release: "edition", holding: "copy" };
export const entityLabel = (type: string): string => ENTITY_LABELS[type] ?? type;

export interface FieldState extends FieldDiff {
  key: string;
  /** `current` ≠ `original`: a person changed it since the proposal was filed. */
  changedByPerson: boolean;
  /** Changed by a person *and* the proposal would set something else: needs an explicit choice. */
  conflict: boolean;
}

/**
 * The diff rows of one operation with their flags. `current` is only computed while the proposal
 * is pending (contract 13.3) and is always `null` for a create, so nothing is flagged otherwise.
 */
export function fieldStates(op: ProposalOperation, pending: boolean): FieldState[] {
  return op.diff.map((d) => {
    const changedByPerson = pending && isTargeted(op) && !sameValue(d.current, d.original);
    return { ...d, key: fieldKey(op.seq, d.field), changedByPerson, conflict: changedByPerson && !sameValue(d.current, d.proposed) };
  });
}

/**
 * What the reviewer's choices were made against: the proposal's revision and, per operation, the
 * target's revision now, every base's revision now and each field's current value. When any of
 * it changes (a refetch brings a newer value for a field already chosen), the decision panel
 * starts over, so a choice is never applied to a value the reviewer did not see (R1-07).
 */
export function draftKey(view: ProposalView): string {
  const seen = canonical([
    view.revision,
    view.operations.map((o) => [o.seq, o.current_revision, o.already_applied, o.base_revisions.map((b) => [b.entity_type, b.id, b.current_revision]), o.diff.map((d) => [d.field, d.current])]),
  ]);
  let h = 5381;
  for (let i = 0; i < seen.length; i++) h = ((h * 33) ^ seen.charCodeAt(i)) >>> 0;
  return `${view.revision}:${h.toString(36)}`;
}

export const conflicts = (view: ProposalView): FieldState[] =>
  view.status === "PENDING" ? view.operations.flatMap((op) => fieldStates(op, true).filter((f) => f.conflict)) : [];

/* ------------------------------------------------------------------ editing */

export type EditorKind = "text" | "number" | "boolean" | "json";

export function editorKind(sample: unknown): EditorKind {
  if (typeof sample === "number") return "number";
  if (typeof sample === "boolean") return "boolean";
  if (sample === null || sample === undefined || typeof sample === "string") return "text";
  return "json";
}

/** The text an editor starts from. */
export function editText(sample: unknown): string {
  if (sample === null || sample === undefined) return "";
  if (typeof sample === "string") return sample;
  if (typeof sample === "number" || typeof sample === "boolean") return String(sample);
  return JSON.stringify(sample, null, 2);
}

export type Parsed = { ok: true; value: unknown } | { ok: false; message: string };

/** Parse an edited value back to the payload's type. An emptied text or number is `null`. */
export function parseEdit(raw: string, sample: unknown): Parsed {
  switch (editorKind(sample)) {
    case "text":
      return { ok: true, value: raw.trim() === "" ? null : raw };
    case "number": {
      if (raw.trim() === "") return { ok: true, value: null };
      const n = Number(raw);
      return Number.isFinite(n) ? { ok: true, value: n } : { ok: false, message: "must be a number" };
    }
    case "boolean":
      return raw === "true" || raw === "false" ? { ok: true, value: raw === "true" } : { ok: false, message: "must be yes or no" };
    case "json":
      try {
        return { ok: true, value: JSON.parse(raw) as unknown };
      } catch {
        return { ok: false, message: "is not valid JSON" };
      }
  }
}

/* ------------------------------------------------------------------ decision */

export type Decision =
  /**
   * Approve with these choices (`resolutions`; empty = as filed). `modified`: some choice differs
   * from the proposal (a kept value, an edit, a skipped change).
   */
  | { kind: "approve"; resolutions: OperationResolution[]; modified: boolean }
  /** Something still needs the reviewer: an unchosen conflict or an unreadable edit. */
  | { kind: "blocked"; problems: string[] }
  /** The reviewer's choices leave nothing to apply (every change kept as it is): reject instead. */
  | { kind: "empty" };

export const fieldLabel = (field: string): string => {
  const s = field.replaceAll("_", " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

type FieldChoice = NonNullable<OperationResolution["fields"]>[string];

/**
 * What approving with this draft sends: per operation, the reviewer's explicit choice for each
 * conflicting field ("current" keeps the person's value, so the field is not written) and each
 * edited value. Everything else is applied as proposed. The server applies the filed operations
 * against the records as they are then, leaving out fields that already have their value and
 * skipping changes that are already true, so nothing here depends on revisions or on which
 * changes will turn out to be no-ops.
 */
export function decide(view: ProposalView, draft: Draft): Decision {
  const pending = view.status === "PENDING";
  const problems: string[] = [];
  const resolutions: OperationResolution[] = [];
  let modified = false;
  let applies = false;
  const many = view.operations.length > 1;
  const where = (op: ProposalOperation, field: string) => `${fieldLabel(field)}${many ? ` (change ${op.seq})` : ""}`;

  for (const op of view.operations) {
    const fields: Record<string, FieldChoice> = {};
    let skip = false;
    for (const f of fieldStates(op, pending)) {
      if (!f.conflict) continue;
      const choice = draft.choices[f.key];
      if (!choice) {
        problems.push(`Choose which value to keep for ${where(op, f.field)}.`);
      } else if (choice === "proposed") {
        fields[f.field] = "proposed";
      } else if (isUpdate(op) && f.field in op.payload) {
        fields[f.field] = "current";
        modified = true;
      } else {
        // An identifier operation's diff field is the whole identifier: keeping the person's
        // state means not running the operation at all.
        skip = true;
        modified = true;
      }
    }
    for (const key of Object.keys(op.payload)) {
      const raw = draft.edits[fieldKey(op.seq, key)];
      if (raw === undefined || fields[key] === "current") continue;
      const parsed = parseEdit(raw, op.payload[key]);
      if (!parsed.ok) {
        problems.push(`${where(op, key)} ${parsed.message}.`);
      } else if (!sameValue(parsed.value, op.payload[key])) {
        fields[key] = { edited: parsed.value };
        modified = true;
      }
    }
    if (skip) {
      resolutions.push({ seq: op.seq, skip: true });
      continue;
    }
    const keys = Object.keys(op.payload);
    if (!(isUpdate(op) && keys.length > 0 && keys.every((k) => fields[k] === "current"))) applies = true;
    if (Object.keys(fields).length > 0) resolutions.push({ seq: op.seq, skip: false, fields });
  }
  if (problems.length) return { kind: "blocked", problems };
  if (!applies) return { kind: "empty" };
  return { kind: "approve", resolutions, modified };
}

export const SKIP_LABELS: Record<string, string> = {
  SKIPPED_BY_REVIEWER: "Not applied: the reviewer skipped it.",
  KEPT_CURRENT: "Not applied: the reviewer kept the current values.",
  NO_CHANGE: "Not applied: the record already had these values.",
  ALREADY_ATTACHED: "Not applied: the identifier was already there.",
  ALREADY_DELETED: "Not applied: the identifier was already removed.",
};
export const skipLabel = (reason: string): string => SKIP_LABELS[reason] ?? `Not applied (${reason}).`;

/* ------------------------------------------------------------------ display */

/** Plain-text rendering of a diff value (never HTML): lists one item per line. */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "(none)";
  if (typeof value === "string") return value === "" ? "(empty)" : value;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.length === 0 ? "(none)" : value.map(formatItem).join("\n");
  return formatItem(value);
}

function formatItem(item: unknown): string {
  if (item === null || typeof item !== "object" || Array.isArray(item)) return typeof item === "string" ? item : JSON.stringify(item);
  return Object.entries(item as Record<string, unknown>)
    .filter(([, v]) => v !== null && v !== undefined && !(Array.isArray(v) && v.length === 0))
    .map(([k, v]) => `${fieldLabel(k)}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join(", ");
}

export const COMMAND_LABELS: Record<string, string> = {
  CreateCatalogEntry: "Add a catalog entry",
  AddWork: "Add a title",
  UpdateWork: "Edit a title",
  AddRelease: "Add an edition",
  UpdateRelease: "Edit an edition",
  AddHolding: "Add a copy",
  UpdateHolding: "Edit a copy",
  AttachIdentifier: "Add an identifier",
  DeleteIdentifier: "Remove an identifier",
  CommitIntake: "Add a scanned item",
};
export const commandLabel = (c: string): string => COMMAND_LABELS[c] ?? c;

export const REASON_LABELS: Record<string, string> = {
  UNVERIFIED_RELEASE_MAPPING: "Edition not verified",
  DESTRUCTIVE_OPERATION: "Removes or retires something",
  USER_CONFIRMED_FIELD_CHANGE: "Changes a field a person entered",
  COVERAGE_CLAIM: "Claims season coverage",
  IDENTIFIER_CONFLICT: "Identifier already used elsewhere",
  BULK_OPERATION: "Many changes at once",
};
export const reasonLabel = (r: string): string => REASON_LABELS[r] ?? r;

export const CONFIDENCE_LABELS: Record<string, string> = {
  EXACT_IDENTIFIER: "Exact identifier match",
  PROBABLE_WORK: "Probable title match",
  TITLE_ONLY: "Title only",
  UNVERIFIED_RELEASE: "Unverified edition",
};

export const ORIGIN_LABELS: Record<string, string> = {
  DIRECT: "Suggested directly",
  REVIEW_FALLBACK: "Held for review",
};

export const STATUS_LABELS: Record<string, string> = {
  PENDING: "Pending",
  APPROVED: "Approved",
  REJECTED: "Rejected",
  WITHDRAWN: "Withdrawn",
};

/** The app page of an operation's target, when it has one. */
export function targetPath(type: string | null | undefined, id: string | null | undefined): string | null {
  if (!type || !id) return null;
  const base = { work: "/works", release: "/releases", holding: "/holdings" }[type.toLowerCase()];
  return base ? `${base}/${id}` : null;
}

/** "just now", "5 min ago", "3 h ago", "2 days ago". */
export function age(iso: string, now: number = Date.now()): string {
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  const d = Math.round(h / 24);
  return `${d} ${d === 1 ? "day" : "days"} ago`;
}

/** "agent:malcador" -> "malcador (agent)"; a person's label stays readable too. */
export function actorName(a: { kind: string; label: string }): string {
  const name = a.label.includes(":") ? a.label.slice(a.label.indexOf(":") + 1) : a.label;
  return a.kind === "agent" ? `${name} (agent)` : name;
}
