/** Pure helpers for the guided intake: what to send for a confirmed add, and form defaults. */
import type { IntakeCommitRequest, MediaHint, ResolveResult } from "@/lib/api/intake";
import type { WorkType } from "@/lib/api/types";
import type { ScanResult } from "@/lib/scanner";
import { formatsToInput, type FormatRow } from "@/features/library/editors";
import { emptyHoldingForm, holdingCreateFields, type HoldingForm } from "@/features/library/holding-fields";
import type { Candidate } from "@/lib/api/metadata";
import { applyCandidate, needsFormat, type CandidateChoices } from "./candidate-intake";
import type { Defaults } from "./session";

/** What the confirmed copy attaches to. */
export type Target =
  /** A Release the server matched by code (or the duplicate the user chose): add a copy. */
  | { kind: "release"; releaseId: string; label: string }
  /** A known Work, new edition of it. */
  | { kind: "work"; workId: string; label: string }
  /** Nothing local: a new Work and Release. */
  | { kind: "new" };

export interface ConfirmForm {
  type: WorkType;
  title: string;
  edition: string;
  formats: FormatRow[];
  holding: HoldingForm;
}

export function defaultWorkType(hint: MediaHint | null, result: ResolveResult | null): WorkType {
  if (hint) return hint;
  return result?.classification.scheme === "ISBN_13" ? "BOOK" : "FILM";
}

/** Defaults come from the last confirmed add of this session: same shelf, same format. */
export function initialForm(type: WorkType, d: Defaults): ConfirmForm {
  return {
    type,
    title: "",
    edition: "",
    formats: d.formats.map((code) => ({ code, quantity: "", description: "", technical_notes: "" })),
    holding: {
      ...emptyHoldingForm,
      ownership_kind: d.ownership_kind,
      location_id: d.location_id,
      digital_provider_id: d.digital_provider_id,
      condition: d.condition,
    },
  };
}

export interface BuildArgs {
  target: Target;
  scan: ScanResult;
  hint: MediaHint | null;
  form: ConfirmForm;
  acceptInvalid: boolean;
  acknowledge: boolean;
  /** A provider suggestion the user chose (target "new" only); its confirmed fields ride along. */
  candidate?: Candidate | null;
  choices?: CandidateChoices;
  /** The state an AI analysis suggested (`cross_check.suggested_metadata_state`); new Work and Release take it. */
  state?: "PROVISIONAL" | "NEEDS_VERIFICATION";
}

/** Dotted field errors are keyed like the server's (`work.title`, `holding.location_id`). */
export function buildCommit(a: BuildArgs): { body: IntakeCommitRequest; errors: Record<string, string> } {
  const { target, scan, hint, form } = a;
  const errors: Record<string, string> = {};
  const hold = holdingCreateFields(form.holding);
  for (const [k, v] of Object.entries(hold.errors)) errors[`holding.${k}`] = v;
  if (target.kind === "new" && form.title.trim() === "") errors["work.title"] = "Enter a title.";

  const scanBody = {
    raw_code: scan.raw_code,
    symbology: scan.symbology,
    addon: scan.addon,
    media_hint: hint,
    accept_invalid: a.acceptInvalid,
  };
  const cand = target.kind === "new" && a.candidate && a.choices ? applyCandidate({ candidate: a.candidate, choices: a.choices, title: form.title, edition: form.edition }) : null;
  if (cand) Object.assign(errors, cand.errors);
  // A Work-level suggestion says nothing about the format: the user must choose it.
  if (cand && a.candidate && needsFormat(a.candidate) && !form.formats.some((f) => f.code)) {
    errors["release.formats"] = "Choose the format you own. The provider only identified the title.";
  }
  const newRelease = {
    mode: "new" as const,
    content_role: "MAIN" as const,
    metadata_state: a.state ?? ("PROVISIONAL" as const),
    ...cand?.release,
    ...(form.edition.trim() && { edition_name: form.edition.trim() }),
    ...(form.formats.length > 0 && { formats: formatsToInput(form.formats) }),
  };

  const body: IntakeCommitRequest = {
    acknowledge_duplicates: a.acknowledge,
    scan: scanBody,
    holding: hold.fields,
    ...(target.kind === "release" && { release: { mode: "existing" as const, release_id: target.releaseId } }),
    ...(target.kind === "work" && { work: { mode: "existing" as const, work_id: target.workId }, release: newRelease }),
    ...(target.kind === "new" && {
      work: { mode: "new" as const, type: form.type, title: form.title.trim(), metadata_state: a.state ?? ("PROVISIONAL" as const), ...cand?.work },
      release: newRelease,
      ...(cand && cand.confirmed.length > 0 && { candidate_id: a.candidate!.id, confirmed_fields: cand.confirmed }),
    }),
  } as IntakeCommitRequest;
  return { body, errors };
}

/** Remembered for the next scan of this session. */
export function defaultsFrom(form: ConfirmForm, releaseWasNew: boolean, prev: Defaults): Partial<Defaults> {
  const h = form.holding;
  return {
    ownership_kind: h.ownership_kind,
    location_id: h.location_id,
    digital_provider_id: h.digital_provider_id,
    condition: h.condition,
    formats: releaseWasNew ? form.formats.map((f) => f.code).filter(Boolean) : prev.formats,
  };
}
