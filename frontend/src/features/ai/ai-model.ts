/** Pure helpers for the AI-assisted intake screens: fixed messages, labels and the new-entry field choices. */
import type { AiAnalysis, AiErrorCode, AiIdentifierCheck } from "@/lib/api/ai";
import type { Candidate } from "@/lib/api/metadata";
import type { CreatorRow } from "@/features/library/editors";

/** Fixed, authored text per `error.code`. */
export const FAILURE_MESSAGES: Record<AiErrorCode, string> = {
  ai_unavailable: "AI assistance was switched off or is not configured, so nothing was sent.",
  ai_timeout: "The AI model did not answer in time.",
  ai_unreachable: "The AI model server could not be reached.",
  ai_refused: "The AI endpoint was refused by the server's outbound safety rules. Ask whoever runs this server to check its address.",
  ai_auth_failed: "The AI model server rejected the server's key. Ask whoever runs this server to check it.",
  ai_rate_limited: "The AI model server is busy (too many requests). Try again in a little while.",
  ai_http_error: "The AI model server answered with an error.",
  ai_output_invalid: "The AI model's answer could not be used. It did not match the expected format, so it was discarded.",
  image_unavailable: "That photo is no longer available.",
  image_too_large: "That photo is too large to send to the AI model.",
  actor_not_allowed: "You are no longer allowed to use AI assistance.",
  interrupted: "The server restarted while the AI model was working. Nothing was sent again.",
  internal: "Something went wrong on the server; you can continue manually.",
};

export const failureMessage = (code: AiErrorCode): string => FAILURE_MESSAGES[code] ?? "The AI analysis failed.";

/** Why AI cannot be used right now (`GET /ai/status` `reason`). */
export const UNUSABLE_REASONS: Record<string, string> = {
  disabled: "AI assistance is switched off on this server.",
  not_configured: "AI assistance is on but has no endpoint or model configured.",
  key_file_unreadable: "AI assistance is on but its key file cannot be read.",
};

export const CERTAINTY_LABELS = { CLEARLY_VISIBLE: "clearly visible", PARTLY_VISIBLE: "partly visible", INFERRED: "inferred, not seen" } as const;

export const LOCATION_LABELS = {
  FRONT_COVER: "front cover",
  BACK_COVER: "back cover",
  SPINE: "spine",
  TITLE_PAGE: "title page",
  DISC_LABEL: "disc label",
  PACKAGING: "packaging",
  DESCRIPTION: "your description",
  OTHER: "elsewhere",
} as const;

export const CHECK_LABELS: Record<AiIdentifierCheck["status"], { label: string; text: string }> = {
  CONFIRMED_LOCAL: { label: "Found in your library", text: "This code is already on an item in your library." },
  CONFIRMED_PROVIDER: { label: "Confirmed by a metadata source", text: "A metadata source knows this code." },
  UNCONFIRMED: { label: "Unconfirmed", text: "The check digit is valid, but nothing in your library or in a metadata source knows this code. The model may have misread it." },
  INVALID: { label: "Invalid code", text: "The check digit is wrong, so this code is not used." },
};

export const PLAIN_HTTP_WARNING = "The AI endpoint uses plain HTTP: photos and text cross your network unencrypted.";

/** The fields of an AI candidate a new entry can take, in form order. */
export const NEW_ENTRY_FIELDS = ["work.title", "work.creators", "release.release_year", "release.edition_name", "release.identifiers"] as const;
export type NewEntryField = (typeof NEW_ENTRY_FIELDS)[number];

export const SCALAR_FIELDS: readonly NewEntryField[] = ["work.title", "release.release_year", "release.edition_name"];

export function offeredNewEntryFields(c: Candidate): NewEntryField[] {
  return NEW_ENTRY_FIELDS.filter((f) => f in c.suggested);
}

/** The person's decision for a new entry: which fields they accepted and what the scalar values now say. */
export interface NewEntryChoice {
  /** `null` when the AI produced no candidate: only the photo can still be kept (I21). */
  candidate: Candidate | null;
  analysis: AiAnalysis;
  /** Fields ticked "use". */
  accepted: NewEntryField[];
  /** Scalar values as edited by the person (a string per scalar field). */
  values: Partial<Record<NewEntryField, string>>;
  /** A photo sent with the analysis: keep it on the new entry (`attach_analysis_image`). */
  keepPhoto?: boolean;
}

/** The analysis whose photo the commit keeps, if the person chose to (contract 14.1 I21). */
export const photoToKeep = (c: NewEntryChoice | null): string | undefined => (c?.keepPhoto && c.analysis.source.kind === "UPLOAD" ? c.analysis.id : undefined);

/** A commit refused because the analysis photo can no longer be kept (`analysis_image_used` / `_unavailable`). */
export const PHOTO_GONE_CODES = ["analysis_image_used", "analysis_image_unavailable"] as const;

export const suggestedText = (c: Candidate, f: NewEntryField): string => {
  const v = c.suggested[f]?.value;
  return v === null || v === undefined ? "" : String(v);
};

/** The AI's suggested creators as editor rows (what the CreatorsEditor is prefilled with). */
export function suggestedCreatorRows(c: Candidate): CreatorRow[] {
  const v = c.suggested["work.creators"]?.value;
  if (!Array.isArray(v)) return [];
  return v.flatMap((x) => {
    const o = x as { name?: unknown; role?: unknown; role_detail?: unknown };
    return typeof o.name === "string" && typeof o.role === "string" ? [{ name: o.name, role: o.role as CreatorRow["role"], role_detail: typeof o.role_detail === "string" ? o.role_detail : "" }] : [];
  });
}

const rowKey = (r: CreatorRow) => `${r.name.trim()}\u0000${r.role}\u0000${r.role_detail.trim()}`;

/** True while the editor rows are exactly the AI's suggestion (same people, roles, details, order). */
export function creatorsUnchanged(c: Candidate, rows: readonly CreatorRow[]): boolean {
  const ai = suggestedCreatorRows(c);
  return ai.length === rows.length && ai.every((r, i) => rowKey(r) === rowKey(rows[i]!));
}

/**
 * `confirmed_fields` for a commit: an accepted field is confirmed only while the form still holds the
 * AI's value (an edited value is the person's own and is sent as a normal field). Creators follow the
 * same rule: confirmed only while the editor rows are unchanged from the suggestion.
 */
export function confirmedFields(c: Candidate, accepted: readonly NewEntryField[], current: Partial<Record<NewEntryField, string>>, creators: readonly CreatorRow[] = suggestedCreatorRows(c)): NewEntryField[] {
  return accepted.filter((f) => {
    if (!(f in c.suggested)) return false;
    if (f === "work.creators") return creatorsUnchanged(c, creators);
    return !SCALAR_FIELDS.includes(f) || (current[f] ?? "").trim() === suggestedText(c, f);
  });
}

/** The state the review screen announces and a commit from this analysis applies to the new Work and Release. */
export const aiSuggestedState = (a: AiAnalysis): "PROVISIONAL" | "NEEDS_VERIFICATION" => a.cross_check?.suggested_metadata_state ?? "NEEDS_VERIFICATION";

/** The cross-check entry for a suggested identifier. */
export function checkFor(a: AiAnalysis, scheme: string, value: string): AiIdentifierCheck | undefined {
  return a.cross_check?.identifiers.find((i) => i.scheme === scheme && i.normalized_value === value);
}

export const STATE_LABELS = { PROVISIONAL: "Provisional", NEEDS_VERIFICATION: "Needs verification" } as const;
