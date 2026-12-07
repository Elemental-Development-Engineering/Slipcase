/**
 * Turning a provider candidate into a confirmed intake add (M4-09; api-contract 11.3 "Committing from
 * a candidate"). The rules the UI enforces:
 *  - a confirmed field is sent by name in `confirmed_fields`; its value must equal the candidate's, so a
 *    field the user edits stops being "confirmed" and is sent as their own (manual) value;
 *  - a Work-level suggestion (disc UPC, TMDB, any title-only match) never pre-fills a release claim: no
 *    release.* field is offered, and the user must set the format themselves.
 */
import type { Candidate } from "@/lib/api/metadata";
import { formatValue, isEditionLevel } from "@/features/metadata/candidate-model";
import type { NewReleaseInput } from "@/lib/api/types";

/** Scalar fields offered as editable "use this" rows (title and edition live in the main form). */
const SCALARS = [
  "work.description",
  "work.original_year",
  "work.primary_language",
  "release.display_name",
  "release.publisher_or_studio",
  "release.release_year",
  "release.release_date",
  "release.region_code",
  "release.language",
] as const;
const YEARS = new Set(["work.original_year", "release.release_year"]);

export interface CandidateChoices {
  use: Record<string, boolean>;
  text: Record<string, string>;
}

const has = (c: Candidate, f: string) => f in c.suggested;
const text = (c: Candidate, f: string) => formatValue(c.suggested[f]?.value);

/** Extra rows (beyond title and edition) this candidate may fill on a *new* Work/Release. */
export function offeredFields(c: Candidate): string[] {
  const edition = isEditionLevel(c);
  const out: string[] = SCALARS.filter((f) => has(c, f) && (edition || f.startsWith("work."))) as string[];
  if (has(c, "work.creators")) out.push("work.creators");
  if (edition && has(c, "release.identifiers")) out.push("release.identifiers");
  return out;
}

export function initialChoices(c: Candidate): CandidateChoices {
  const use: Record<string, boolean> = {};
  const t: Record<string, string> = {};
  for (const f of offeredFields(c)) {
    use[f] = true;
    t[f] = text(c, f);
  }
  return { use, text: t };
}

export const candidateTitleText = (c: Candidate): string => text(c, "work.title");
/** Edition name is a release claim: only an edition-level candidate may pre-fill it. */
export const candidateEditionText = (c: Candidate): string => (isEditionLevel(c) ? text(c, "release.edition_name") : "");

export interface ApplyArgs {
  candidate: Candidate;
  choices: CandidateChoices;
  title: string;
  edition: string;
}

export interface Applied {
  work: Record<string, unknown>;
  release: Partial<NewReleaseInput>;
  confirmed: string[];
  errors: Record<string, string>;
}

/** Fields and `confirmed_fields` to add to the commit body for the user's current form state. */
export function applyCandidate(a: ApplyArgs): Applied {
  const { candidate: c, choices } = a;
  const out: Applied = { work: {}, release: {}, confirmed: [], errors: {} };
  if (has(c, "work.title") && a.title.trim() === text(c, "work.title")) out.confirmed.push("work.title");
  if (isEditionLevel(c) && has(c, "release.edition_name") && a.edition.trim() === text(c, "release.edition_name")) out.confirmed.push("release.edition_name");

  for (const f of offeredFields(c)) {
    if (!choices.use[f]) continue;
    if (f === "work.creators" || f === "release.identifiers") {
      out.confirmed.push(f); // the server fills these from the candidate
      continue;
    }
    const raw = (choices.text[f] ?? "").trim();
    if (raw === "") continue;
    if (raw === text(c, f)) {
      out.confirmed.push(f); // unchanged: confirmed, filled from the candidate
      continue;
    }
    // Edited: the user's own value, sent as a normal field (not confirmed from the provider).
    const key = f.split(".")[1]!;
    let value: string | number = raw;
    if (YEARS.has(f)) {
      if (!/^\d{1,4}$/.test(raw) || Number(raw) < 1) {
        out.errors[f] = "Enter a whole year, or untick this row.";
        continue;
      }
      value = Number(raw);
    }
    if (f.startsWith("work.")) out.work[key] = value;
    else (out.release as Record<string, unknown>)[key] = value;
  }
  return out;
}

/** What the provider could and could not pin down, for the confirm view. */
export function levelNote(c: Candidate): { edition: boolean; text: string } {
  if (isEditionLevel(c)) {
    return { edition: true, text: "Matched by the code itself, so edition details are provider data for this exact edition. Check them before you save." };
  }
  return {
    edition: false,
    text: "This suggestion identifies the title only. The exact edition, format and region are unconfirmed, so none are filled in. Choose the format you own.",
  };
}

export const needsFormat = (c: Candidate): boolean => !isEditionLevel(c);
