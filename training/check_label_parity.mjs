// check_label_parity.mjs - Runs the extension's own labelling code (pageReader.js and candidateLabel()
// from content.js) in jsdom, for training/test_training_format.py to compare with training/labels.py.
// Input on stdin: {"documents": [html, ...], "strings": [text, ...]}. Not meant to be run by hand.
// Needs jsdom (npm install --save-dev jsdom).

import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

const here = new URL(".", import.meta.url);

let input = "";
for await (const chunk of process.stdin) input += chunk;
const { documents, strings } = JSON.parse(input);

// jsdom has no layout, so two DOM properties are filled in the way labels.py reads HTML:
// innerText = text without <script>/<style>/<noscript>/<template>; isContentEditable = inherited attribute.
function polyfill(window) {
  const textOf = (node) => {
    if (node.nodeType === 3) return node.data;
    if (node.nodeType !== 1 || ["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"].includes(node.tagName)) return "";
    return Array.from(node.childNodes).map(textOf).join("");
  };
  Object.defineProperty(window.HTMLElement.prototype, "innerText", { get() { return textOf(this); } });
  Object.defineProperty(window.HTMLElement.prototype, "isContentEditable", {
    get() {
      for (let n = this; n && n.nodeType === 1; n = n.parentElement) {
        const v = n.getAttribute("contenteditable");
        if (v !== null) return ["", "true", "plaintext-only"].includes(v.toLowerCase());
      }
      return false;
    },
  });
}

// pageReader.js reads the global `document`
const first = new JSDOM("<!DOCTYPE html><body></body>");
polyfill(first.window);
globalThis.document = first.window.document;
const { roleOf, nameOf, isInteractive } = await import(new URL("../src/tabtabgologic/pageReader.js", here));
// Not Gmail here, so redact() leaves every label as it is (as labels.py does)
const { redact } = await import(new URL("../src/tabtabgologic/redaction.js", here));

// candidateLabel() lives inside content.js's closure: take its source text, so a change there shows up here
const contentJs = readFileSync(new URL("../src/content.js", here), "utf8");
const start = contentJs.indexOf("function candidateLabel(button) {");
const end = contentJs.indexOf("\n  }\n", start) + 4;
const JEV_LABEL_MAX_CHARS = Number(contentJs.match(/JEV_LABEL_MAX_CHARS = (\d+)/)[1]);
const candidateLabel = new Function(
  "JEV_LABEL_MAX_CHARS",
  "redact",
  `${contentJs.slice(start, end)}; return candidateLabel;`,
)(JEV_LABEL_MAX_CHARS, redact);

// The fields of extractFeatures() (expandedCandidateExtractor.js) that candidateLabel reads.
// extractFeatures uses textContent; innerText here (as in labels.py). It only matters for elements
// without a name, which Dynamic detection never offers.
function features(el) {
  const ariaLabel = el.getAttribute("aria-label") || "";
  const tooltip = el.getAttribute("data-tooltip") || "";
  const title = el.getAttribute("title") || "";
  let text = el.innerText.trim() || el.getAttribute("value") || el.getAttribute("placeholder") ||
    el.getAttribute("alt") || title || ariaLabel || tooltip || "";
  text = (text || "").trim().substring(0, 220);
  return { name: nameOf(el), ariaLabel, tooltip, text, title, tagName: el.tagName.toLowerCase() };
}

const elements = [];
for (const html of documents) {
  const dom = new JSDOM(html);
  polyfill(dom.window);
  globalThis.document = dom.window.document;
  for (const el of dom.window.document.querySelectorAll("[data-k]")) {
    elements.push({
      k: el.getAttribute("data-k"),
      role: roleOf(el),
      name: nameOf(el),
      interactive: isInteractive(el),
      label: candidateLabel({ features: features(el) }),
    });
  }
}

const cleaned = strings.map((s) => (s || "").replace(/\s+/g, " ").trim().slice(0, JEV_LABEL_MAX_CHARS));
process.stdout.write(JSON.stringify({ elements, strings: cleaned, maxChars: JEV_LABEL_MAX_CHARS }));
