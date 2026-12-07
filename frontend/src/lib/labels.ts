import type { Condition, HoldingStatus, MetadataState, OwnershipKind, WorkType } from "./api/client";
import type { ContentRole, CoverageStatus, CreatorRole, Cut, FormatKind, InputScheme, MatchedOn, ProviderKind, SeriesKind } from "./api/types";

export const WORK_TYPES: { value: WorkType; label: string }[] = [
  { value: "BOOK", label: "Book" },
  { value: "FILM", label: "Film" },
  { value: "TV_SERIES", label: "TV series" },
];

export const METADATA_STATES: { value: MetadataState; label: string }[] = [
  { value: "VERIFIED", label: "Known" },
  { value: "PROVISIONAL", label: "Provisional" },
  { value: "NEEDS_VERIFICATION", label: "Needs verification" },
];

export const OWNERSHIP_KINDS: { value: OwnershipKind; label: string }[] = [
  { value: "PHYSICAL", label: "Physical copy" },
  { value: "OWNED_FILE", label: "Owned file" },
  { value: "STOREFRONT_ENTITLEMENT", label: "Storefront licence" },
];

export const HOLDING_STATUSES: { value: HoldingStatus; label: string }[] = [
  { value: "OWNED", label: "Owned" },
  { value: "NO_LONGER_OWNED", label: "No longer owned" },
  { value: "LOST", label: "Lost" },
];

export const CONDITIONS: { value: Condition; label: string }[] = [
  { value: "NEW", label: "New" },
  { value: "LIKE_NEW", label: "Like new" },
  { value: "GOOD", label: "Good" },
  { value: "FAIR", label: "Fair" },
  { value: "POOR", label: "Poor" },
  { value: "DAMAGED", label: "Damaged" },
];

type Options = { value: string; label: string }[];

export function labelOf(options: Options, value: string | null | undefined): string {
  if (!value) return "";
  return options.find((o) => o.value === value)?.label ?? value;
}

/* ---- M2 vocabularies (closed enums of reference-data `enums`; labels are UI copy) ---- */

export const CREATOR_ROLES: { value: CreatorRole; label: string }[] = [
  { value: "AUTHOR", label: "Author" },
  { value: "EDITOR", label: "Editor" },
  { value: "TRANSLATOR", label: "Translator" },
  { value: "ILLUSTRATOR", label: "Illustrator" },
  { value: "NARRATOR", label: "Narrator" },
  { value: "DIRECTOR", label: "Director" },
  { value: "WRITER", label: "Writer" },
  { value: "CREATOR", label: "Creator" },
  { value: "PRODUCER", label: "Producer" },
  { value: "OTHER", label: "Other" },
];

export const SERIES_KINDS: { value: SeriesKind; label: string }[] = [
  { value: "BOOK_SERIES", label: "Book series" },
  { value: "FILM_FRANCHISE", label: "Film franchise" },
  { value: "OTHER", label: "Other" },
];

export const COVERAGE_STATUSES: { value: CoverageStatus; label: string }[] = [
  { value: "COMPLETE", label: "Complete" },
  { value: "PARTIAL", label: "Partial" },
  { value: "UNKNOWN", label: "Listed, episodes unknown" },
];

export const CONTENT_ROLES: { value: ContentRole; label: string }[] = [
  { value: "MAIN", label: "Main" },
  { value: "BONUS", label: "Bonus" },
  { value: "OTHER", label: "Other" },
];

export const CUTS: { value: Cut; label: string }[] = [
  { value: "THEATRICAL", label: "Theatrical" },
  { value: "EXTENDED", label: "Extended" },
  { value: "DIRECTORS_CUT", label: "Director's cut" },
  { value: "UNRATED", label: "Unrated" },
  { value: "OTHER", label: "Other" },
  { value: "UNKNOWN", label: "Unknown" },
];

export const PROVIDER_KINDS: { value: ProviderKind; label: string }[] = [
  { value: "STOREFRONT", label: "Online storefront" },
  { value: "LOCAL_STORAGE", label: "Local storage" },
  { value: "OTHER", label: "Other" },
];

export const FORMAT_KINDS: { value: FormatKind; label: string }[] = [
  { value: "PHYSICAL", label: "Physical" },
  { value: "DIGITAL", label: "Digital" },
];

export const MATCHED_ON_LABELS: Record<MatchedOn, string> = {
  title: "title",
  creators: "creators",
  series: "series",
  releases: "editions",
  identifiers: "identifiers",
};

export const INPUT_SCHEME_LABELS: Record<InputScheme, string> = {
  ISBN_10: "ISBN-10",
  ISBN_13: "ISBN-13",
  UPC_A: "UPC-A",
  UPC_E: "UPC-E",
  EAN_13: "EAN-13",
  EAN_8: "EAN-8",
  GTIN_14: "GTIN-14",
  OPEN_LIBRARY_WORK: "Open Library work ID",
  OPEN_LIBRARY_EDITION: "Open Library edition ID",
  GOOGLE_BOOKS_VOLUME: "Google Books volume ID",
  TMDB_MOVIE: "TMDB movie ID",
  TMDB_TV: "TMDB TV ID",
  CUSTOM: "Custom code",
};

/** Input schemes a Release may carry (contract 8.16, rule 1) and those a Work may carry. */
export const RELEASE_INPUT_SCHEMES: InputScheme[] = [
  "ISBN_13", "ISBN_10", "EAN_13", "UPC_A", "UPC_E", "EAN_8", "GTIN_14", "OPEN_LIBRARY_EDITION", "GOOGLE_BOOKS_VOLUME", "CUSTOM",
];
export const WORK_INPUT_SCHEMES: InputScheme[] = ["OPEN_LIBRARY_WORK", "TMDB_MOVIE", "TMDB_TV", "CUSTOM"];
export const BARCODE_INPUT_SCHEMES: ReadonlySet<string> = new Set(["ISBN_10", "ISBN_13", "UPC_A", "UPC_E", "EAN_13", "EAN_8", "GTIN_14"]);

export const SEASON_LABEL = (n: number): string => (n === 0 ? "Specials" : `Season ${n}`);
