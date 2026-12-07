import { tapLink } from "@/lib/utils";
import { PROVIDERS } from "./providers";

/** Provider attribution and terms. Linked from the footer and from Settings. */
export function DataSourcesPage() {
  return (
    <article className="flex max-w-prose flex-col gap-6">
      <header>
        <h1 className="font-serif text-3xl leading-tight">About data sources</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          Accession can look up titles, authors and artwork from outside services. This is optional and off until an administrator enables a provider. Nothing a provider
          suggests changes your catalog until you accept it, and anything you have confirmed yourself is never overwritten silently.
        </p>
      </header>
      {PROVIDERS.map((p) => (
        <section key={p.key} className="flex flex-col gap-2 rounded-md border bg-card p-4" aria-labelledby={`src-${p.key}`} data-testid={`source-${p.key}`}>
          <h2 id={`src-${p.key}`} className="text-lg font-medium">
            {p.name}
          </h2>
          <p className="text-sm">{p.supplies}</p>
          <p className="text-sm">{p.attribution}</p>
          {p.logo && (
            // TMDB's rules: the unmodified logo, linked to TMDB, and less prominent than Accession's own name
            // (the h1 above is 30px serif; this is 16px tall). Width follows the file's aspect ratio.
            <a className="inline-flex min-h-11 items-center self-start" href={p.site} target="_blank" rel="noopener noreferrer">
              <img src={p.logo.src} alt={p.logo.alt} className="h-4 w-auto" data-testid={`logo-${p.key}`} />
            </a>
          )}
          <p className="flex flex-wrap items-center gap-x-2 text-sm">
            <a className={tapLink} href={p.site} target="_blank" rel="noopener noreferrer">
              {p.siteLabel}
            </a>
            {" · "}
            <a className={tapLink} href={p.termsUrl} target="_blank" rel="noopener noreferrer">
              Terms
            </a>
          </p>
        </section>
      ))}
      <p className="text-xs text-muted-foreground">
        Text from providers is shown as plain text and treated as data, never as instructions. Cover images from a provider carry that provider&apos;s attribution.
      </p>
    </article>
  );
}
