import { tapLink } from "@/lib/utils";
import { Link } from "react-router";
import { SecureAddressOffer, useSecureAddress } from "./SecureAddress";

/**
 * In-app summary of docs/deployment.md section 4 ("HTTPS on phones"), linked from the plain-HTTP
 * notice on the Scan screen. Plain text only: no external URLs ship in the bundle.
 */
export function HttpsHelpPage() {
  const secureUrl = useSecureAddress();
  return (
    <article className="mx-auto flex max-w-xl flex-col gap-4">
      <h1 className="font-serif text-2xl">Set up HTTPS for live scanning</h1>

      <p className="text-sm">
        Browsers only allow camera access on a secure (HTTPS) page. A plain <code>http</code> address on your local network
        (for example one that is just numbers) does not qualify, so the live scanner stays off there. Until you use an HTTPS
        address, the Scan screen still works: take or upload a photo of the barcode (it is decoded on your phone and never
        uploaded), or type the code.
      </p>

      {secureUrl && (
        <section className="flex flex-col gap-2" aria-labelledby="secure-address-heading">
          <h2 id="secure-address-heading" className="text-base font-semibold">
            Use this server&apos;s secure address
          </h2>
          <p className="text-sm">
            Accession makes its own HTTPS certificate and also answers on a secure address. You stay signed in when you switch.
          </p>
          <SecureAddressOffer url={secureUrl} />
        </section>
      )}

      <section className="flex flex-col gap-2">
        <h2 className="text-base font-semibold">Without the warning</h2>
        <p className="text-sm">
          Accession&apos;s own certificate is accepted once per phone, after a warning. A certificate your phones already trust
          avoids the warning and is the better choice when you have one:
        </p>
        <ul className="flex list-disc flex-col gap-2 pl-5 text-sm">
          <li>
            <strong>Tailscale</strong> (simplest, when the host and your phones are on a tailnet): in the install folder, run{" "}
            <code>./accession https on</code>. It publishes Accession at a <code>*.ts.net</code> address with a certificate your phones
            already trust, prints that address, and adds that name to Settings → Other addresses for you. By hand: run Tailscale Serve on the host so it proxies a{" "}
            <code>*.ts.net</code> address to Accession on loopback, then set <code>BASE_URL</code> to that https address
            (<code>TRUSTED_PROXIES</code> is optional; the deployment guide, Profile 2, explains the trade-off).
          </li>
          <li>
            <strong>An existing reverse proxy</strong> (Caddy, nginx, Traefik and similar) in front of Accession, with a real or
            internal-CA certificate. Set <code>BASE_URL</code> to the public https address.
          </li>
          <li>
            <strong>Your own certificate files</strong>: set both <code>TLS_CERT_FILE</code> and <code>TLS_KEY_FILE</code> and
            Accession serves HTTPS with them on its main port. The certificate can come from <code>tailscale cert</code>, an
            internal CA, or mkcert (install its root CA on every phone).
          </li>
        </ul>
      </section>

      <p className="text-sm">
        After changing the address, open Accession from the phone using the new https address and allow the camera when asked.
        Test the exact path your phones will use. Full steps are in the deployment guide shipped with Accession, section 4
        (<code>docs/deployment.md</code>).
      </p>

      <p className="text-sm">
        Your old address keeps working. Accession always answers at local network addresses made of numbers, such as 192.168.1.20
        or a Tailscale 100.x.y.z address, so computers on your network can keep using it. If you open Accession by a name that is not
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
