import { tapLink } from "@/lib/utils";
import { Link } from "react-router";

/**
 * In-app summary of docs/deployment.md section 4 ("HTTPS on phones"), linked from the plain-HTTP
 * notice on the Scan screen. Plain text only: no external URLs ship in the bundle.
 */
export function HttpsHelpPage() {
  return (
    <article className="mx-auto flex max-w-xl flex-col gap-4">
      <h1 className="font-serif text-2xl">Set up HTTPS for live scanning</h1>

      <p className="text-sm">
        Browsers only allow camera access on a secure (HTTPS) page. A plain <code>http</code> address on your local network
        (for example one that is just numbers) does not qualify, so the live scanner stays off there. Until you use an HTTPS
        address, the Scan screen still works: take or upload a photo of the barcode (it is decoded on your phone and never
        uploaded), or type the code.
      </p>

      <section className="flex flex-col gap-2">
        <h2 className="text-base font-semibold">Connection options</h2>
        <ul className="flex list-disc flex-col gap-2 pl-5 text-sm">
          <li>
            <strong>Tailscale</strong> (simplest, when the host and your phones are on a tailnet): in the install folder, run{" "}
            <code>./slipcase https on</code>. It publishes Slipcase at a <code>*.ts.net</code> address with a certificate your phones
            already trust, prints that address, and adds that name to Settings → Other addresses for you. By hand: run Tailscale Serve on the host so it proxies a{" "}
            <code>*.ts.net</code> address to Slipcase on loopback. With either method, set <code>BASE_URL</code> to the HTTPS address or configure
            {" "}<code>TRUSTED_PROXIES</code> with the proxy’s exact IP so Slipcase issues secure session cookies.
          </li>
          <li>
            <strong>An existing reverse proxy</strong> (Caddy, nginx, Traefik and similar) in front of Slipcase, with a real or
            internal-CA certificate. Set <code>BASE_URL</code> to the public https address.
          </li>
          <li>
            <strong>Your own certificate files</strong>: set both <code>TLS_CERT_FILE</code> and <code>TLS_KEY_FILE</code> and
            Slipcase serves HTTPS with them on its main port. The certificate can come from <code>tailscale cert</code>, an
            internal CA, or mkcert (install its root CA on every phone).
          </li>
        </ul>
      </section>

      <p className="text-sm">
        Open the HTTPS address on your phone, sign in, and allow the camera when asked.
        Test the exact path your phones will use. Full steps are in the deployment guide shipped with Slipcase, section 4
        (<code>docs/deployment.md</code>).
      </p>

      <p className="text-sm">
        Your old address keeps working. Slipcase always answers at local network addresses made of numbers, such as 192.168.1.20
        or a Tailscale 100.x.y.z address, so computers on your network can keep using it. If you open Slipcase by a name that is not
        its base URL, an administrator adds that name under Settings → Other addresses; no restart is needed.
      </p>

      <p className="text-sm">
        <Link className={tapLink} to="/scan">
          Back to Scan
        </Link>
      </p>
    </article>
  );
}
