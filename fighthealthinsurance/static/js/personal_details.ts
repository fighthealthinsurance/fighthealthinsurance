// What "Remove personal details" takes out, for both boxes it sits under: the
// denial letter on the scan page (scrub_scrub.ts) and the medical records on
// the health history page (health_history.ts), which also runs it on each
// file as it is read. The pages differ in where the details come from and in
// the mark left behind; what is found is decided here.

import { takeOutTypedValues, typedValue, type TypedValue } from "./typed_value_pattern";

// The mark left where nothing puts the detail back. The health history can be
// faxed as it is, so it gets these words and not a {{FIRST_NAME}}.
export const REMOVED = "[removed]";

// One box the person typed in, and what its value is replaced by.
export interface Detail {
  value: string;
  mark: string;
  // Taken out on its own.
  remove: boolean;
  // Also looked for run together with each box that joins ("AnnDoe").
  paired: boolean;
  joins: boolean;
}

// Identifiers found by their label or their shape. A date with no birth date
// label is left alone: dates of visits and tests are what an appeal needs.
const LABELLED: RegExp[] = [
  /(\b(?:MRN|Medical Record (?:Number|No\.?|#))[ \t]*[:#]*[ \t]*)[A-Z]{0,3}-?\d[\w-]{3,}/gi,
  /(\b(?:DOB|D\.O\.B\.?|Date of Birth|Birth ?date)[ \t]*:?[ \t]*)(?:\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}|[A-Z][a-z]{2,8}\.? \d{1,2},? \d{4})/gi,
  /(\b(?:SSN|Social Security (?:Number|No\.?|#))[ \t]*[:#]*[ \t]*)\d{3}[- ]?\d{2}[- ]?\d{4}\b/gi,
];
const SSN_SHAPE = /\b\d{3}-\d{2}-\d{4}\b/g;
const REMOVED_IN_A_ROW = /\[removed\](?:[ \t]+\[removed\])+/g;

export function takeOutDetails(text: string, details: Detail[]): string {
  const values: [TypedValue, string][] = [];
  for (const detail of details) {
    const typed = detail.remove ? typedValue(detail.value) : null;
    if (typed === null) {
      continue;
    }
    values.push([typed, detail.mark]);
    if (!detail.paired) {
      continue;
    }
    for (const other of details) {
      const together = other.joins ? typedValue(detail.value + other.value) : null;
      if (together !== null) {
        values.push([together, detail.mark + " " + other.mark]);
      }
    }
  }
  let cleaned = takeOutTypedValues(text, values);
  for (const pattern of LABELLED) {
    cleaned = cleaned.replace(pattern, (_match: string, label: string) => label + REMOVED);
  }
  return cleaned.replace(SSN_SHAPE, REMOVED).replace(REMOVED_IN_A_ROW, REMOVED);
}

// The same for text nothing is put back into: plain values, plain marks.
export function takeOutForGood(text: string, known: (string | null)[]): string {
  const details: Detail[] = [];
  for (const value of known) {
    if (value) {
      details.push({ value, mark: REMOVED, remove: true, paired: true, joins: true });
    }
  }
  return takeOutDetails(text, details);
}
