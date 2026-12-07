// Renders clean barcode PNGs with bwip-js. Called by scripts/gen_barcode_fixtures.py.
// stdin: JSON [{file, bcid, text}], argv[2]: output directory.
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import bwipjs from "bwip-js";

const outDir = process.argv[2];
const items = JSON.parse(
  await new Promise((res) => {
    let s = "";
    process.stdin.on("data", (d) => (s += d));
    process.stdin.on("end", () => res(s));
  }),
);

for (const { file, bcid, text } of items) {
  const png = await bwipjs.toBuffer({
    bcid,
    text,
    scale: 4,
    height: 18,
    includetext: true,
    textxalign: "center",
    paddingwidth: 12,
    paddingheight: 8,
    backgroundcolor: "FFFFFF",
  });
  writeFileSync(join(outDir, file), png);
}
