// Personal details taken out of medical records as they are read on the
// health history page (health_history.ts). Records repeat the person's name
// and identifiers on every page, and none of it helps an appeal.
//
// The mark left behind is plain words, not one of the site's {{FIRST_NAME}}
// placeholders: the health history can be faxed as it is, and nothing puts
// those back there.
//
// Best effort, and the page says so: the person checks the text before Next.

import { takeOutTypedValues, typedValue, type TypedValue } from "./typed_value_pattern";

const REMOVED = "[removed]";

// Identifiers found by their label or their shape. A date with no birth date
// label is left alone: dates of visits and tests are what an appeal needs.
const LABELLED: RegExp[] = [
  /(\b(?:MRN|Medical Record (?:Number|No\.?|#))[ \t]*[:#]*[ \t]*)[A-Z]{0,3}-?\d[\w-]{3,}/gi,
  /(\b(?:DOB|D\.O\.B\.?|Date of Birth|Birth ?date)[ \t]*:?[ \t]*)(?:\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}|[A-Z][a-z]{2,8}\.? \d{1,2},? \d{4})/gi,
  /(\b(?:SSN|Social Security (?:Number|No\.?|#))[ \t]*[:#]*[ \t]*)\d{3}[- ]?\d{2}[- ]?\d{4}\b/gi,
];
const SSN_SHAPE = /\b\d{3}-\d{2}-\d{4}\b/g;

// The text without the values given (the name, street and email the person
// typed on the scan page) and without labelled identifiers.
export function removeRecordDetails(text: string, known: (string | null)[]): string {
  const values: [TypedValue, string][] = [];
  for (const value of known) {
    const typed = value ? typedValue(value) : null;
    if (typed !== null) {
      values.push([typed, REMOVED]);
    }
  }
  let cleaned = takeOutTypedValues(text, values);
  for (const pattern of LABELLED) {
    cleaned = cleaned.replace(pattern, (_match: string, label: string) => label + REMOVED);
  }
  return cleaned.replace(SSN_SHAPE, REMOVED);
}
