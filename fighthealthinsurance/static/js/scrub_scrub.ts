import {
  setLocalStorageItemWithTTL,
  type ScrubberStorageKey,
} from "./shared";
import { isNotAName } from "./label_words";
import { asRemovals, type ChangedLetter, joinMatches, type Match, spansOf } from "./letter_removals";
import { endOfWordAt, findTypedValues, takeOutRuns, typedValue, type TypedValue } from "./typed_value_pattern";

// What may stand between an ID's label and the ID.
const TO_THE_ID = "(?:\\s*(?:number|no|is|#)\\b)?(?:[\\s:#.=|*()\\-\u2013\u2014]|\\{(?!\\{))*";
// An ID: something with a digit in it, all of it ("XYZ 123-45-678"), up to a
// label run together with it ("G123Group ID", but not "G123GROUP456"), or else
// one word, which is looked at in idIn.
const NEXT_LABEL =
  "(?:(?:group|subscriber)(?:\\s+(?:id|number)|(?:id|number)(?![A-Z0-9]))" +
  "|(?:member|pati?ents?)(?:['\u2019]s)?(?::|[ \\t]+(?:name|id|number)\\b)" +
  "|(?:pati?ents?|dear)\\s+[^\\W\\d])";
const ID_CHARACTER = `(?:(?!${NEXT_LABEL})[A-Z0-9])`;
const AN_ID =
  `((?:[A-Z]{1,4}[ /-])?${ID_CHARACTER}*\\d${ID_CHARACTER}*(?:[-/](?:(?=[A-Z]*\\d)${ID_CHARACTER}+|[A-Z]{1,2}\\b))*|[A-Z0-9]+)`;

// A word of a name, accents, hyphens and apostrophes included.
const NAME_WORD = "[\\w\u00c0-\u024f'\u2019-]+";

// Each finds what comes after a label, its first group. The label stays.
//
// The middle column is the storage key, typed so a new rule cannot store
// under a key that clearFormData does not clear.
type ScrubRegex = [RegExp, ScrubberStorageKey, string];
var scrubRegex: ScrubRegex[] = [
  // "patent" is how a scan often reads "patient".
  [
    new RegExp("pati?ents?:?\\s+(\\w+)", "gmi"),
    "name",
    "{{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp(
      "(?:pati?ent|member|subscriber)(?:['\u2019]s)?[ \\t]+name[ \\t]*:\\s*" +
        `(${NAME_WORD}(?:[ \\t]+[A-Z]\\.?(?!${NAME_WORD}))?(?:[ \\t]+${NAME_WORD})?)`,
      "gmi",
    ),
    "name",
    "{{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("member:\\s+(\\w+)", "gmi"),
    "name",
    "{{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("dear\\s+(\\w+(?:\\s+\\w+)?)", "gmi"),
    "name",
    "{{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("subscriber\\s*(?:id|number)" + TO_THE_ID + AN_ID, "gmi"),
    "subscriber_id",
    "{{SCSID}}",
  ],
  [
    new RegExp("group\\s*(?:id|number)" + TO_THE_ID + AN_ID, "gmi"),
    "group_id",
    "{{GPID}}",
  ],
  [
    new RegExp("group\\s*[#.]?\\s*:\\s*" + AN_ID, "gmi"),
    "group_id",
    "{{GPID}}",
  ],
];

// Whether a label is one, not the end of "inpatient" or "endear". Scans run
// lines together, so "Ref G12Patient: Ann" and "PartDear Ann" count too.
function startsALabel(text: string, index: number): boolean {
  const before = text.slice(Math.max(0, index - 3), index);
  return !/(?:in|out)$/i.test(before) && (!/[A-Za-z\u00c0-\u024f]$/.test(before) || /^[A-Z][a-z]/.test(text.slice(index)));
}

// The part of what follows a label that may be a name, as [start, end), or
// null: without the words at either end that are nobody's ("Dear Mr Doe",
// "Dear Ann" with "Your claim" on the next line) or that the person put back.
function nameIn(
  text: string,
  start: number,
  end: number,
  label: string,
  leftIn: (start: number, end: number) => boolean,
): [number, number] | null {
  // "Patient name:" with "Claim 627012" on the next line.
  const isNumber = (word: string): boolean => /name[ \t]*:/i.test(label) && /^\d+$/.test(word);
  const words = Array.from(text.slice(start, end).matchAll(new RegExp(NAME_WORD, "g")))
    .map((word): [number, number] => [start + word.index, endOfWordAt(text, start + word.index + word[0].length)])
    .filter(
      // "Patient Bill of Rights"
      ([from, to]) =>
        !leftIn(from, to) &&
        !isNumber(text.slice(from, to)) &&
        !isNotAName(text.slice(from, to), label) &&
        (/^dear/i.test(label) || !/^[ \t]+of\b/i.test(text.slice(to, to + 9))),
    );
  return words.length === 0 ? null : [words[0][0], words[words.length - 1][1]];
}

// The ID after a label, or null for the rest of a sentence ("the group
// number on your card") and for a company ("Group: Acme"). One with no digit
// in it is one only in capitals, on the same line as "ID:" or "number:".
function idIn(text: string, from: number, start: number, end: number): [number, number] | null {
  const said = text.slice(start, end);
  if (/\d/.test(said)) {
    return /^[A-Za-z]*[a-z][A-Za-z]* /.test(said) ? null : [start, /[A-Za-z0-9]/.test(text.charAt(end)) ? end : endOfWordAt(text, end)];
  }
  const label = text.slice(from, start);
  const named = /(?:id|number)[^\n]*[:#][^\n]*$/i.test(label);
  return named && /^[A-Z]{3,}$/.test(said) && !isNotAName(said, label) ? [start, endOfWordAt(text, end)] : null;
}

// What the label rules find. The first of each kind is kept in the browser
// for the finished appeal.
function labelMatches(text: string, leftIn: (start: number, end: number) => boolean): Match[] {
  const matches: Match[] = [];
  for (let i = 0; i < scrubRegex.length; i++) {
    const isName = scrubRegex[i][1] === "name";
    let stored = false;
    for (const match of Array.from(text.matchAll(scrubRegex[i][0]))) {
      const end = match.index + match[0].length;
      const start = end - match[1].length;
      if (isName && !startsALabel(text, match.index)) {
        continue;
      }
      const span = isName ? nameIn(text, start, end, match[0], leftIn) : idIn(text, match.index, start, end);
      if (span === null || leftIn(span[0], span[1])) {
        continue;
      }
      matches.push({ start: span[0], end: span[1], put: scrubRegex[i][2], sources: [scrubRegex[i][1]], weak: isName });
      if (stored) {
        continue;
      }
      stored = true;
      // Don't log the match itself -- it is the patient name/ID being scrubbed.
      console.debug("scrub: rule matched, storing under", scrubRegex[i][1]);
      // Through the same helper as every other field on the page, so this
      // respects the "Remember form data" setting and carries the same
      // expiry. A bare setItem here wrote the name or the member id to the
      // browser whatever the person had chosen.
      try {
        setLocalStorageItemWithTTL(scrubRegex[i][1], text.slice(span[0], span[1]));
      } catch {
        // Full storage: not remembered, but it still comes out of the letter.
      }
    }
  }
  return matches;
}

// Mapping from store_* input IDs to {{PLACEHOLDER}} format
const storeIdToPlaceholder: Record<string, string> = {
  store_fname: "{{FIRST_NAME}}",
  store_lname: "{{LAST_NAME}}",
  store_street: "{{ADDRESS}}",
  store_city: "{{CITY}}",
  store_state: "{{STATE}}",
  store_zip: "{{ZIP_CODE}}",
  email: "{{Your Email Address}}",
  email_address: "{{Your Email Address}}",
  subscriber_id: "{{SCSID}}",
  group_id: "{{GPID}}",
  phone_number: "{{Your Phone Number}}",
};

// The boxes a person types in. A tick box's value is set by the page, not
// typed: store_raw_email's is "checked", and taken out of the letter it
// turned every "checked" in it into a placeholder.
const TYPED_INPUT_TYPES = ["text", "email", "tel", "search", "number"];

function typedIn(node: HTMLInputElement): boolean {
  return TYPED_INPUT_TYPES.indexOf(node.type) >= 0 && node.value !== "";
}

// A box typed in on the same page that is not about the person, marked
// data-scrub="skip": what was denied and the condition on the chat path's
// terms page (assistant_terms.html). It is not an About you box, so its words
// are not taken out on their own, and it is never run together with one
// either: a first name typed "Ann " with "MRI" took "Ann MRI" out of the
// letter as "{{FIRST_NAME}} {{assistant_procedure}}", a placeholder nothing
// puts back. No box on the intake page is marked.
function leftInTheLetter(node: HTMLInputElement): boolean {
  return node.getAttribute("data-scrub") === "skip";
}

// The boxes whose value is taken out of the letter: About you, and the
// email. The letter is kept and may be read by staff, and the email only as
// "how we store it" says, so an email left in the letter got around that.
function removedFromTheLetter(node: HTMLInputElement): boolean {
  return (node.id.startsWith("store_") || node.id === "email") && typedIn(node);
}

// What is typed on the page now, as it is looked for in the letter.
interface TypedFields {
  values: [TypedValue, string][];
  // The id of the box, or boxes, each of those was typed in.
  sources: string[][];
}

function typedFields(): TypedFields {
  var reservedTokens: [TypedValue, string][] = [];
  const sources: string[][] = [];
  var nodes = document.querySelectorAll("input");
  for (let i = 0; i < nodes.length; i++) {
    var node = nodes[i];
    // What the person typed is found however the letter spaces it, and a
    // value of one word only where it stands whole: a typed "123 Sample
    // Street Apt 4B" matches the street with "Apt 4B" on the line under it,
    // a typed "283 24th St" takes out all of "283 24th Street", and a typed
    // "Ann" leaves "annual" alone (typed_value_pattern.ts).
    const typed = removedFromTheLetter(node) ? typedValue(node.value) : null;
    if (typed !== null) {
      const placeholder = storeIdToPlaceholder[node.id] || `{{${node.id}}}`;
      reservedTokens.push([typed, placeholder]);
      sources.push([node.id]);
      // Each About you box is also looked for run together with every
      // other typed box ("AnnDoe"); the email box, which main did not read,
      // only on its own.
      if (node.id === "email") {
        continue;
      }
      for (let j = 0; j < nodes.length; j++) {
        var secondNode = nodes[j];
        const together =
          typedIn(secondNode) && !leftInTheLetter(secondNode)
            ? typedValue(node.value + secondNode.value)
            : null;
        if (together !== null) {
          const secondPlaceholder = storeIdToPlaceholder[secondNode.id] || `{{${secondNode.id}}}`;
          reservedTokens.push([together, placeholder + " " + secondPlaceholder]);
          sources.push([node.id, secondNode.id]);
        }
      }
    }
  }
  return { values: reservedTokens, sources };
}

// The letter with the personal details that can be found in it taken out:
// what the person typed in About you, what follows a label ("Dear",
// "Patient:", "Group ID"), and what `earlier` says came out before. The text
// is the letter as read, and all of them are looked for in it before any is
// taken out. Nothing that lies in one of the `kept` texts, the ones the
// person put back, comes out.
export function scrubLetter(text: string, kept: string[] = [], earlier: Match[] = []): ChangedLetter {
  const fields = typedFields();
  // Log only sizes: the raw text and the reserved-token regexes contain PII.
  console.debug(
    "scrub: text length",
    text.length,
    "reserved tokens",
    fields.values.length,
    "rules",
    scrubRegex.length,
  );
  const keptSpans = spansOf(text, kept);
  const leftIn = (start: number, end: number): boolean =>
    keptSpans.some(([from, to]) => from <= start && end <= to);
  const typed = findTypedValues(text, fields.values).map(
    ({ start, end, value }): Match => ({
      start,
      end,
      put: fields.values[value][1],
      sources: fields.sources[value],
      weak: false,
    }),
  );
  const matches = labelMatches(text, leftIn)
    .concat(typed, earlier)
    .filter((one) => !leftIn(one.start, one.end));
  const runs = joinMatches(text, matches);
  return {
    // With replace(), which is what tests/js/scrub_differential.cjs follows.
    text: takeOutRuns(
      text,
      runs.map(({ start, end, put }) => ({ start, end, placeholders: [put] })),
    ),
    removals: asRemovals(text, runs),
  };
}
