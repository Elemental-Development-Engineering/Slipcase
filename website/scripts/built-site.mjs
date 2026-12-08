import { readdirSync } from "node:fs";
import { join } from "node:path";
import { parse } from "parse5";

/** @param {string} directory @returns {IterableIterator<string>} */
export function* builtFiles(directory) {
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) yield* builtFiles(path);
    if (entry.isFile()) yield path;
  }
}

/** @param {string} markup */
export function* markupElements(markup) {
  // Include fallback markup that browsers render when JavaScript is disabled.
  const document = parse(markup, { scriptingEnabled: false });

  /** @param {import("parse5").DefaultTreeAdapterTypes.Node} node */
  function* visit(node, inTemplate = false) {
    if ("tagName" in node) {
      const attrs = new Map(node.attrs.map(({ prefix, name, value }) => [
        prefix ? `${prefix}:${name}` : name.toLowerCase(), value,
      ]));
      const text = node.childNodes.map((child) => "value" in child ? child.value : "").join("");
      yield { tag: node.tagName.toLowerCase(), attrs, text, namespace: node.namespaceURI, inTemplate };
    }
    if ("childNodes" in node) {
      for (const child of node.childNodes) yield* visit(child, inTemplate);
    }
    if ("content" in node) yield* visit(node.content, true);
  }

  yield* visit(document);
}

/** @param {string} value */
export function normalizeUrl(value) {
  // The URL parser discards ASCII tabs/newlines and trims leading/trailing C0 controls.
  return value.replace(/[\t\n\r]/g, "").replace(/^[\x00-\x20]+|[\x00-\x20]+$/g, "");
}

/** @param {string} value */
export function* srcsetUrls(value) {
  // A URL token may contain commas (for example in a data URL). A trailing
  // comma or a comma after the descriptors separates the next candidate.
  const token = /[^\t\n\f\r ,][^\t\n\f\r ]*/g;
  const descriptors = /^(?:\([^)]*\)|[^,(])*?,/;
  for (let candidate; (candidate = token.exec(value));) {
    const url = candidate[0].replace(/,+$/, "");
    yield url;
    if (url === candidate[0]) {
      const separator = descriptors.exec(value.slice(token.lastIndex));
      if (!separator) return;
      token.lastIndex += separator[0].length;
    }
  }
}
