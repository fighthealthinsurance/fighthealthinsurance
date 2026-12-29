import {
  setLocalStorageItemWithTTL,
  type ScrubberStorageKey,
} from "./shared";
import { type ChangedLetter, type Edit, type Removal, spansOf, takeOut } from "./letter_removals";
import { takeOutRuns, typedValue, typedValueRuns, type TypedValue } from "./typed_value_pattern";

// The middle column is the storage key, typed so a new rule cannot store
// under a key that clearFormData does not clear.
type ScrubRegex = [RegExp, ScrubberStorageKey, string];
var scrubRegex: ScrubRegex[] = [
  [
    new RegExp("patents?:?\\s+(?<token>\\w+)", "gmi"),
    "name",
    "Patient: {{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("patients?:?\\s+(?<token>\\w+)", "gmi"),
    "name",
    "Patient: {{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("member:\\s+(?<token>\\w+)", "gmi"),
    "name",
    "Member: {{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("member:\\s+(?<token>\\w+\\s+\\w+)", "gmi"),
    "name",
    "Member: {{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("dear\\s+(?<token>\\w+\\s+\\w+)", "gmi"),
    "name",
    "Dear {{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [
    new RegExp("dear\\s+(?<token>\\w+\\s+\\w+)\\s*\.?\\w+", "gmi"),
    "name",
    "Dear {{FIRST_NAME}} {{LAST_NAME}}",
  ],
  [new RegExp("dear\\s+(?<token>\\w+)", "gmi"), "name", "Dear {{FIRST_NAME}} {{LAST_NAME}}"],
  [
    new RegExp("Subscriber\\s*ID\\s*(?!\\{\\{).?\\s*(?!\\{\\{).?\\s*(?<token>\\w+)", "gmi"),
    "subscriber_id",
    "Subscriber ID: {{SCSID}}",
  ],
  [
    new RegExp("Group\\s*ID\\s*(?!\\{\\{).?\\s*(?!\\{\\{).?\\s*(?<token>\\w+)", "gmi"),
    "group_id",
    "Group ID: {{GPID}}",
  ],
  [
    new RegExp("Group\\s*(?!\\{\\{).?\\s*:\\s*(?<token>\\w+)", "gmi"),
    "group_id",
    "Group ID: {{GPID}}",
  ],
  [
    new RegExp("Subscriber\\s*number\\s*(?!\\{\\{).?\\s*(?!\\{\\{).?\\s*(?<token>\\w+)", "gmi"),
    "subscriber_id",
    "Subscriber ID: {{SCSID}}",
  ],
  [
    new RegExp("Group\\s*number\\s*(?!\\{\\{).?\\s*(?!\\{\\{).?\\s*(?<token>\\w+)", "gmi"),
    "group_id",
    "Group ID: {{GPID}}",
  ],
];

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

// "the patient has tried" and "your inpatient stay" are prose, not a name
// after a label: no colon, and a word in lower case after it. The "patient"
// rules took "has" for a name, which was bearable behind a button and is not
// now that every letter goes through them. A name the person typed comes out
// of such a sentence all the same, as a typed value.
const PATIENT_IN_PROSE = new RegExp("^[Pp][Aa][Tt][Ii]?[Ee][Nn][Tt][Ss]?\\s+\\p{Ll}", "u");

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

// Where the text holds what is typed on the page now, and what goes there.
// Nothing that lies in one of the `kept` texts.
export function typedEdits(text: string, kept: string[] = [], fields: TypedFields = typedFields()): Edit[] {
  const leaveIn = spansOf(text, kept);
  return typedValueRuns(text, fields.values)
    .filter((run) => !leaveIn.some(([from, to]) => from <= run.start && run.end <= to))
    .map((run) => ({
      start: run.start,
      end: run.end,
      put: run.placeholders.join(" "),
      sources: run.values.flatMap((value) => fields.sources[value]),
    }));
}

// The letter with the personal details that can be found in it taken out:
// what follows a label ("Dear", "Patient:", "Group ID"), then what the
// person typed in About you. Each one is added to `removals`, which says
// where it now is in the text, so it can be shown and put back. Nothing that
// lies in one of the `kept` texts, the ones the person put back, comes out.
export function scrubLetter(
  text: string,
  earlier: Removal[] = [],
  kept: string[] = [],
): ChangedLetter {
  let removals = earlier;
  const moves: [number, number, number][] = [];
  // Notes replacements made in one go in the text as it was before them.
  // The text itself is changed with replace(), which is what
  // tests/js/scrub_differential.cjs follows it by.
  const record = (before: string, edits: Edit[]): void => {
    const changed = takeOut(before, removals, edits);
    removals = changed.removals;
    moves.push(...changed.moves);
  };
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
  for (let i = 0; i < scrubRegex.length; i++) {
    const before = text;
    const leaveIn = spansOf(before, kept);
    const taken: { start: number; end: number }[] = [];
    // The matches, each with its label rule's token.
    const found: [string, string][] = [];
    text = before.replace(scrubRegex[i][0], (matched: string, token: string, start: number) => {
      const end = start + matched.length;
      if (PATIENT_IN_PROSE.test(matched) || leaveIn.some(([from, to]) => from <= start && end <= to)) {
        return matched;
      }
      found.push([matched, token]);
      taken.push({ start, end });
      return scrubRegex[i][2];
    });
    record(
      before,
      taken.map((span) => ({ ...span, put: scrubRegex[i][2], sources: [scrubRegex[i][1]] })),
    );
    const match = found[0];
    if (match !== undefined) {
      // Don't log the match itself -- it is the patient name/ID being scrubbed.
      console.debug("scrub: rule matched, storing under", scrubRegex[i][1]);
      // Through the same helper as every other field on the page, so this
      // respects the "Remember form data" setting and carries the same
      // expiry. A bare setItem here wrote the name or the member id to the
      // browser whatever the person had chosen.
      try {
        setLocalStorageItemWithTTL(scrubRegex[i][1], match[1]);
      } catch {
        // Full storage: not remembered, but it still comes out of the letter.
      }
    }
  }
  // Each value is looked for in the letter as the labels left it, and a
  // match never ends inside a word, so a placeholder no longer needs a space
  // in front of it to keep it off the rest of a word it was cut out of.
  const edits = typedEdits(text, kept, fields);
  record(text, edits);
  text = takeOutRuns(
    text,
    edits.map(({ start, end, put }) => ({ start, end, placeholders: [put] })),
  );
  return { text, removals, moves };
}
