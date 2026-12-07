import { useSyncExternalStore } from "react";
import { Alert } from "@/components/ui/alert";
import { isHostBlocked, subscribeHostBlocked } from "@/lib/api/client";

/**
 * Shown app-wide once the server answers `400 HOST_NOT_ALLOWED`: this address is not (or no longer)
 * one Accession answers at. Says what happened and how to get back, instead of a generic load failure.
 */
export function HostNotAllowedNotice() {
  const blocked = useSyncExternalStore(subscribeHostBlocked, isHostBlocked);
  if (!blocked) return null;
  const host = window.location.hostname;
  return (
    <Alert variant="danger" data-testid="host-not-allowed" className="m-4">
      <p className="font-medium">Accession no longer answers at {host}.</p>
      <p className="mt-1">
        This address is not one of its allowed addresses (perhaps it was just removed). Open Accession at its base URL, or at a local
        network address made of numbers, such as 192.168.1.20, which works whenever Accession answers on your network. To use {host} again, an administrator adds it
        under Settings → Other addresses, or, in the install folder on the server, runs{" "}
        <code className="break-all">docker compose exec accession accession-admin hosts add {host}</code>.
      </p>
    </Alert>
  );
}
