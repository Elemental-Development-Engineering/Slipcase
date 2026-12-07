import { useQuery } from "@tanstack/react-query";
import { useLocation } from "react-router";
import { Button } from "@/components/ui/button";
import { connection, secureAddress } from "@/lib/api/connection";

/**
 * The secure address of the current page (or of `path` in this app) when this one is plain HTTP and the server runs
 * automatic HTTPS (ADR-0014), else null. Asks the server only on an insecure page.
 */
export function useSecureAddress(path?: string): string | null {
  const insecure = typeof window !== "undefined" && !window.isSecureContext;
  const location = useLocation();
  const query = useQuery({
    queryKey: ["connection"],
    queryFn: connection.get,
    enabled: insecure,
    staleTime: Infinity,
    retry: false,
  });
  const port = query.data?.auto_https ? query.data.https_port : null;
  if (!insecure || port == null) return null;
  const here = new URL(window.location.href);
  if (path !== undefined) {
    const target = new URL(path, here);
    here.pathname = target.pathname;
    here.search = target.search;
    here.hash = target.hash;
  } else {
    here.pathname = location.pathname;
    here.search = location.search;
    here.hash = location.hash;
  }
  return secureAddress(here.toString(), port);
}

/**
 * "Switch to the secure address" (from {@link useSecureAddress}), with what the browser will say. A full navigation, not a
 * router link: the secure address is another origin.
 */
export function SecureAddressOffer({ url }: { url: string }) {
  const host = new URL(url).hostname;
  return (
    <div className="flex flex-col items-start gap-2" data-testid="secure-address">
      <Button asChild>
        <a href={url}>Switch to the secure address</a>
      </Button>
      <p className="text-sm">
        The first time, your browser shows a full-page warning. That is expected: the certificate was made by your own Accession
        server for this address, not by a public authority your phone already knows.
      </p>
      <ul className="flex list-disc flex-col gap-1 pl-5 text-sm">
        <li>
          Chrome (and Edge) says “Your connection is not private”: tap <strong>Advanced</strong>, then{" "}
          <strong>Proceed to {host} (unsafe)</strong>.
        </li>
        <li>
          Safari says “This Connection Is Not Private”: tap <strong>Show Details</strong>, then <strong>visit this website</strong>,
          then <strong>Visit Website</strong> to confirm.
        </li>
      </ul>
      <p className="text-sm">The browser remembers the choice, so this happens once per phone.</p>
    </div>
  );
}
