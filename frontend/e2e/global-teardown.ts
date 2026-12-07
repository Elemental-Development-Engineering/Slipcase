import { rmSync } from "node:fs";

/** Remove the throwaway DATA_DIR once the backend has been stopped. */
export default function globalTeardown(): void {
  for (const dir of [process.env.E2E_DATA_DIR, process.env.E2E_AI_DATA_DIR]) {
    if (dir?.includes("accession-e2e-")) rmSync(dir, { recursive: true, force: true });
  }
}
