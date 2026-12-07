/** `GET /api/v1/connection` (api-contract section 8.2, ADR-0014): is automatic HTTPS serving, and on which port. */
import { api, ok, type Schemas } from "./client";

export type Connection = Schemas["ConnectionResponse"];

export const connection = {
  /** Public: answers before anyone signs in. */
  get: () => ok(api.GET("/api/v1/connection")) as Promise<Connection>,
};

/**
 * The secure address of the page at `href`: same host, `https`, the automatic HTTPS port, same path, query and fragment.
 * `URL` keeps IPv6 brackets and drops the port when it is 443.
 */
export function secureAddress(href: string, port: number): string {
  const url = new URL(href);
  url.protocol = "https:";
  url.port = String(port);
  return url.toString();
}
