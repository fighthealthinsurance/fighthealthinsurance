// The text of a Word (.docx) file, read on this device. A .docx is a zip with
// the body as XML in it; this is the browser's side of word_text.py, which
// reads the Word files that do reach the server, and keeps to the same rules:
// the body only, in order, text a tracked change deleted or moved away left
// out, and a text box saved in two forms read once.
//
// It logs nothing: everything in the file is the person's.

import { strFromU8, unzipSync } from "fflate";

const DEFAULT_BODY = "word/document.xml";
const RELATIONSHIPS = "_rels/.rels";
// A small zip can hold a huge part; past this the file is refused.
const MAX_PART_BYTES = 50 * 1024 * 1024;

const WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

// By name as well as type: some systems give a file no type.
export function isDocx(file: { name: string; type: string }): boolean {
  return file.type === WORD_TYPE || /\.docx$/i.test(file.name);
}

const BREAKS: Record<string, string> = {
  "w:tab": "\t",
  "w:ptab": "\t",
  "w:br": "\n",
  "w:cr": "\n",
  "w:noBreakHyphen": "-",
};
const ENTITIES: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" };

function decoded(text: string): string {
  return text.replace(/&(?:#x([0-9a-f]+)|#(\d+)|(\w+));/gi, (whole, hex, decimal, name) => {
    if (name) {
      return ENTITIES[name] ?? whole;
    }
    const code = hex ? parseInt(hex, 16) : parseInt(decimal, 10);
    return code <= 0x10ffff ? String.fromCodePoint(code) : whole;
  });
}

function part(archive: Uint8Array, name: string): string | null {
  const files = unzipSync(archive, {
    filter: (entry) => {
      if (entry.name !== name) {
        return false;
      }
      if (entry.originalSize > MAX_PART_BYTES) {
        throw new Error("Word file too large");
      }
      return true;
    },
  });
  return files[name] ? strFromU8(files[name]) : null;
}

// The body's name in the zip, or Word's usual one.
function bodyName(archive: Uint8Array): string {
  const relationships = (part(archive, RELATIONSHIPS) ?? "").match(/<Relationship\b[^>]*>/g) ?? [];
  for (const relationship of relationships) {
    const target = /\bTarget="\/?([^"]+)"/.exec(relationship);
    if (target && /\bType="[^"]*\/officeDocument"/.test(relationship)) {
      return target[1];
    }
  }
  return DEFAULT_BODY;
}

function bodyText(xml: string): string {
  const pieces: string[] = [];
  const open: string[] = [];
  // How many tags were open where the part being left out began.
  let skippedFrom: number | null = null;
  // For each open mc:AlternateContent, whether one of its forms was read.
  const formRead: boolean[] = [];
  const token = /<!--[\s\S]*?-->|<[?!][^>]*>|<(\/?)([\w:.-]+)((?:"[^"]*"|'[^']*'|[^"'>])*)>|([^<]+)/g;
  let found: RegExpExecArray | null;
  while ((found = token.exec(xml)) !== null) {
    const [, closing, tag, attributes, text] = found;
    if (text !== undefined) {
      if (skippedFrom === null && open[open.length - 1] === "w:t") {
        pieces.push(decoded(text));
      }
      continue;
    }
    if (tag === undefined) {
      continue;
    }
    if (closing) {
      open.pop();
      if (skippedFrom !== null) {
        if (open.length === skippedFrom) {
          skippedFrom = null;
        }
      } else if (tag === "w:p") {
        pieces.push("\n");
      } else if (tag === "mc:AlternateContent") {
        formRead.pop();
      }
      continue;
    }
    const empty = attributes.charAt(attributes.length - 1) === "/";
    if (skippedFrom === null) {
      // w:tabs holds tab stops, not tabs in the text.
      if (BREAKS[tag] !== undefined && open[open.length - 1] === "w:r") {
        pieces.push(BREAKS[tag]);
      } else if (empty && tag === "w:p") {
        pieces.push("\n");
      } else if (!empty && tag === "mc:AlternateContent") {
        formRead.push(false);
      } else if (!empty && (tag === "mc:Choice" || tag === "mc:Fallback") && formRead.length > 0) {
        if (formRead[formRead.length - 1]) {
          skippedFrom = open.length;
        }
        formRead[formRead.length - 1] = true;
      } else if (!empty && tag === "w:moveFrom") {
        skippedFrom = open.length;
      }
    }
    if (!empty) {
      open.push(tag);
    }
  }
  return pieces.join("").trim();
}

// Throws where the file is not a Word file this can read.
export function docxText(archive: Uint8Array): string {
  const xml = part(archive, bodyName(archive));
  if (xml === null) {
    throw new Error("No body in the Word file");
  }
  return bodyText(xml);
}
