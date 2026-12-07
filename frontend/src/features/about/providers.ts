/**
 * Provider attribution text, keyed by provider name.
 * Strings must match backend/accession/providers/*.py (ATTRIBUTION, TERMS_URL) exactly.
 * TEMP: hard-coded until the backend serves an attribution field per provider; then read it from
 * the API and delete this table (candidates already carry `provenance.attribution`).
 */
export interface ProviderInfo {
  key: string;
  name: string;
  /** What the provider supplies. */
  supplies: string;
  attribution: string;
  /** The provider's terms page (the backend's `terms_url`). */
  termsUrl: string;
  /** The provider's site; rendered as a plain outbound link. */
  site: string;
  siteLabel: string;
  /** Required logo, served unmodified from `public/attribution/`. */
  logo?: { src: string; alt: string };
}

export const PROVIDERS: ProviderInfo[] = [
  {
    key: "tmdb",
    name: "TMDB",
    supplies: "Film and TV titles, years, descriptions, cast and crew, and artwork.",
    attribution: "This product uses the TMDB API but is not endorsed or certified by TMDB.",
    termsUrl: "https://www.themoviedb.org/api-terms-of-use",
    site: "https://www.themoviedb.org/",
    siteLabel: "themoviedb.org",
    logo: { src: "/attribution/tmdb-alt-short-blue.svg", alt: "TMDB" },
  },
  {
    key: "openlibrary",
    name: "Open Library",
    supplies: "Book titles, authors, publishers, years and cover images.",
    attribution: "Data from Open Library (openlibrary.org)",
    termsUrl: "https://openlibrary.org/developers/api",
    site: "https://openlibrary.org/",
    siteLabel: "openlibrary.org",
  },
];

export function attributionFor(provider: string): string {
  return PROVIDERS.find((p) => p.key === provider)?.attribution ?? `Data from ${provider}`;
}
