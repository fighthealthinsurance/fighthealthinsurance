// What was taken out of the letter and where it was, so that it can be shown
// to the person and put back. Only positions and text: no page, no storage.
// The originals are the person's name and address, so nothing here logs, and
// they are held in memory only, never stored.

export interface Removal {
  // Where the replacement is in the letter now, as [start, end).
  start: number;
  end: number;
  // What the letter said there, and what it says now.
  original: string;
  replacement: string;
  // Why it came out: the ids of the About you boxes it was typed in, or the
  // storage key of the label rule that found it ("name", "group_id", ...).
  sources: string[];
}

export interface Edit {
  start: number;
  end: number;
  put: string;
  sources: string[];
}

// A letter after a change, what is out of it, and each replacement made to
// get there, in the order made: where it was in the text at that moment, as
// [start, end), and the length of what went in.
export interface ChangedLetter {
  text: string;
  removals: Removal[];
  moves: [number, number, number][];
}

// Every place one of these texts stands in the letter, as [start, end).
export function spansOf(text: string, wanted: string[]): [number, number][] {
  const spans: [number, number][] = [];
  for (const one of wanted) {
    for (let at = text.indexOf(one); one !== "" && at >= 0; at = text.indexOf(one, at + 1)) {
      spans.push([at, at + one.length]);
    }
  }
  return spans;
}

// text.slice(start, end), with the removals in it put back.
function asItWas(text: string, removals: Removal[], start: number, end: number): string {
  let was = "";
  let at = start;
  for (const removal of removals) {
    was += text.slice(at, removal.start) + removal.original;
    at = removal.end;
  }
  return was + text.slice(at, end);
}

// One more replacement in the text, made and recorded. One that runs over an
// earlier removal ("Dear Patient: {{FIRST_NAME}} ..." after "Patient" came
// out) becomes one removal with it, so putting it back gives what the letter
// first said. Removals are kept in the order they stand in the letter.
export function followEdit(text: string, removals: Removal[], edit: Edit): [string, Removal[]] {
  const touched = removals.filter((one) => one.start < edit.end && one.end > edit.start);
  const start = Math.min(edit.start, ...touched.map((one) => one.start));
  const end = Math.max(edit.end, ...touched.map((one) => one.end));
  const by = edit.put.length - (edit.end - edit.start);
  const after = text.slice(0, edit.start) + edit.put + text.slice(edit.end);
  const made: Removal = {
    start,
    end: end + by,
    original: asItWas(text, touched, start, end),
    replacement: after.slice(start, end + by),
    sources: Array.from(new Set(touched.flatMap((one) => one.sources).concat(edit.sources))),
  };
  return [
    after,
    [
      ...removals.filter((one) => one.end <= start && !touched.includes(one)),
      made,
      ...removals
        .filter((one) => one.start >= end && !touched.includes(one))
        .map((one) => ({ ...one, start: one.start + by, end: one.end + by })),
    ],
  ];
}

// The removals still in the letter after the person edited it. The edit is
// taken as one contiguous replacement, what is left between the common start
// and end. A removal it touched is theirs now and can't be put back.
export function followTyping(before: string, after: string, removals: Removal[]): Removal[] {
  if (before === after) {
    return removals;
  }
  const shortest = Math.min(before.length, after.length);
  let head = 0;
  while (head < shortest && before[head] === after[head]) {
    head += 1;
  }
  let tail = 0;
  while (tail < shortest - head && before[before.length - 1 - tail] === after[after.length - 1 - tail]) {
    tail += 1;
  }
  const by = after.length - before.length;
  return removals
    .filter((one) => one.end <= head || one.start >= before.length - tail)
    .map((one) => (one.end <= head ? one : { ...one, start: one.start + by, end: one.end + by }));
}

// The letter with some of the removals put back, and the ones that stay out.
export function putBack(
  text: string,
  removals: Removal[],
  which: (removal: Removal) => boolean,
): ChangedLetter {
  const left: Removal[] = [];
  // Last first, so each is where it was before the change.
  const moves = removals
    .filter(which)
    .map((one): [number, number, number] => [one.start, one.end, one.original.length])
    .reverse();
  let out = "";
  let at = 0;
  for (const one of removals) {
    out += text.slice(at, one.start);
    at = one.end;
    if (which(one)) {
      out += one.original;
    } else {
      left.push({ ...one, start: out.length, end: out.length + one.replacement.length });
      out += one.replacement;
    }
  }
  return { text: out + text.slice(at), removals: left, moves };
}
