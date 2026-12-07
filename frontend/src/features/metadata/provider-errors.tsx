import { Link } from "react-router";
import { useAuth } from "@/features/auth/auth";
import { tapLink } from "@/lib/utils";

/**
 * `details.reason` of a provider failure when the provider answered 401/403: it refused the
 * API key (api-contract §8.24). Also the prefix of a failed `METADATA_FETCH` job's `last_error`.
 */
export const KEY_REJECTED = "invalid_credentials";

/** Where a provider's key and switch live. */
export const METADATA_SOURCES = "/settings#metadata-sources";

const SHORT_NAMES: Record<string, string> = { tmdb: "TMDB", openlibrary: "Open Library", google_books: "Google Books" };

export const shortProviderName = (name: string): string => SHORT_NAMES[name] ?? name;

interface FailureDetails {
  provider?: unknown;
  reason?: unknown;
}

/** Providers whose key was refused, from failure details (`details.failures`, a warning's `details`). */
export function rejectedProviders(failures: readonly (FailureDetails | null | undefined)[]): string[] {
  const out: string[] = [];
  for (const f of failures) {
    if (f && f.reason === KEY_REJECTED && typeof f.provider === "string" && !out.includes(f.provider)) out.push(f.provider);
  }
  return out;
}

/** The provider named by a failed job's `last_error` ("...invalid_credentials: tmdb refused the API key"). */
export function rejectedByJobError(lastError: string | null | undefined): string | null {
  const m = lastError ? new RegExp(`${KEY_REJECTED}: (\\S+)`).exec(lastError) : null;
  return m ? m[1]! : null;
}

/** The plain-text form, for places that only take a string. */
export function keyRejectedText(provider: string): string {
  return `${shortProviderName(provider)} refused the API key. Check it in Settings → Metadata sources.`;
}

function SettingsLink() {
  return (
    <Link className={tapLink} to={METADATA_SOURCES}>
      Settings → Metadata sources
    </Link>
  );
}

/** "TMDB refused the API key. Check it in Settings → Metadata sources." with the link (admins) or who to ask. */
export function KeyRejectedNotice({ provider }: { provider: string }) {
  const { isAdmin } = useAuth();
  const name = shortProviderName(provider);
  if (!isAdmin) return <span data-testid="key-rejected">{name} refused the API key. Ask an administrator to check it in Settings → Metadata sources.</span>;
  return (
    <span data-testid="key-rejected">
      {name} refused the API key. Check it in <SettingsLink />.
    </span>
  );
}

const NONE_ENABLED = "No metadata provider is turned on for this type of item. That is fine: metadata lookup is optional, and you can keep editing by hand.";

/** Why a provider-backed request could not run, when the reason has a fix in Settings. */
export type ProviderNotice = { kind: "key_rejected"; provider: string } | { kind: "none_enabled" };

/** The notice for a 503 `PROVIDER_UNAVAILABLE` whose reason has a fix in Settings (else `null`). */
export function providerNotice(details: Record<string, unknown>): ProviderNotice | null {
  if (details["reason"] === "none_enabled") return { kind: "none_enabled" };
  const failures = Array.isArray(details["failures"]) ? (details["failures"] as FailureDetails[]) : [];
  const provider = rejectedProviders(failures)[0];
  return provider ? { kind: "key_rejected", provider } : null;
}

/** Plain-text form of a notice (for a non-admin, or where only a string fits). */
export function providerNoticeText(notice: ProviderNotice): string {
  return notice.kind === "key_rejected" ? keyRejectedText(notice.provider) : `${NONE_ENABLED} An administrator can switch one on in Settings → Metadata sources.`;
}

export function ProviderNoticeView({ notice }: { notice: ProviderNotice }) {
  const { isAdmin } = useAuth();
  if (notice.kind === "key_rejected") return <KeyRejectedNotice provider={notice.provider} />;
  if (!isAdmin) return <>{providerNoticeText(notice)}</>;
  return (
    <>
      {NONE_ENABLED} You can switch one on in <SettingsLink />.
    </>
  );
}
