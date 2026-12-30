// What was taken out of the letter and where it was, so that it can be shown
// to the person and put back. Only positions and text: no page, no storage.
// The originals are the person's name and address, so nothing here logs.
//
// "As read" is the letter with everything put back. Details are always looked
// for there, never in a letter some have already left: a name taken out first
// would hide the email or the street it is part of.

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

// A place in the letter as read that is to come out, and what goes there.
export interface Match {
  start: number;
  end: number;
  put: string;
  sources: string[];
  // A guess from the word before it, or something that came out earlier. It
  // gives way where what is in About you now says the same.
  weak: boolean;
}

export interface ChangedLetter {
  text: string;
  removals: Removal[];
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

// How much two texts have in common at the start, and at the end.
function commonEnds(before: string, after: string): [number, number] {
  const shortest = Math.min(before.length, after.length);
  let head = 0;
  while (head < shortest && before[head] === after[head]) {
    head += 1;
  }
  let tail = 0;
  while (tail < shortest && before[before.length - 1 - tail] === after[after.length - 1 - tail]) {
    tail += 1;
  }
  return [head, tail];
}

// What one edit changed, taken as one contiguous replacement: [start, end) in
// the text before, and in the text after. Where the letter repeats itself the
// same result can come from an edit in more than one place (either of two
// "Dear {{FIRST_NAME}}" lines deleted), and all of those places are in it.
export function changedPart(before: string, after: string): { was: [number, number]; is: [number, number] } {
  const shortest = Math.min(before.length, after.length);
  const [head, tail] = commonEnds(before, after);
  const start = Math.min(head, shortest - tail);
  const same = Math.min(tail, shortest - head);
  return { was: [start, before.length - same], is: [start, after.length - same] };
}

// Whether most of the shorter of two texts is in the other: one was typed in
// or cut down, not swapped for another letter. Not from changedPart, which
// counts every place the edit may have been as changed.
export function sameLetter(before: string, after: string): boolean {
  const [head, tail] = commonEnds(before, after);
  return after !== "" && (head + tail) * 2 >= Math.min(before.length, after.length);
}

// The removals still in the letter after the person edited it. One the edit
// touched, or may have, is theirs now and can't be put back: a guess could
// put one person's name where another's was.
export function followTyping<T extends { start: number; end: number }>(before: string, after: string, places: T[]): T[] {
  if (before === after) {
    return places;
  }
  const [start, end] = changedPart(before, after).was;
  const by = after.length - before.length;
  return places
    .filter((one) => one.end <= start || one.start >= end)
    .map((one) => (one.end <= start ? one : { ...one, start: one.start + by, end: one.end + by }));
}

// The removals with start and end where the original of each is, in the
// letter as read.
export function whereTheyStood(removals: Removal[]): Removal[] {
  let by = 0;
  return removals.map((one) => {
    const start = one.start + by;
    by += one.original.length - (one.end - one.start);
    return { ...one, start, end: start + one.original.length };
  });
}

// The letter as read.
export function putAllBack(text: string, removals: Removal[]): string {
  let out = "";
  let at = 0;
  for (const one of removals) {
    out += text.slice(at, one.start) + one.original;
    at = one.end;
  }
  return out + text.slice(at);
}

// The stretches that come out, in order, given every match there is. Matches
// that overlap come out as one stretch, with what each of them that is not
// inside another puts there. Of two matches of the same text the first given
// counts.
export function joinMatches(text: string, matches: Match[]): Match[] {
  // A weak one goes where every letter and digit of it is in a sure one.
  const sure = new Uint8Array(text.length);
  for (const one of matches) {
    if (!one.weak) {
      sure.fill(1, one.start, one.end);
    }
  }
  const adds = (one: Match): boolean => {
    for (let at = one.start; at < one.end; at += 1) {
      if (sure[at] === 0 && /[^\s.,;:'"()/-]/.test(text[at])) {
        return true;
      }
    }
    return false;
  };
  const left = matches.filter((one) => !one.weak || adds(one));
  // Array.sort keeps the order given where two are equal.
  left.sort((a, b) => a.start - b.start || b.end - a.end || Number(a.weak) - Number(b.weak));
  const runs: Match[] = [];
  for (const one of left) {
    const last = runs[runs.length - 1];
    if (last === undefined || one.start >= last.end) {
      runs.push({ ...one });
    } else if (one.end > last.end) {
      last.end = one.end;
      last.weak = last.weak || one.weak;
      // "Dear Ann Doe" has put a last name in already when "Doe Smith" is
      // found as the last name.
      if (!last.weak || !last.put.includes(one.put)) {
        last.put += " " + one.put;
      }
      last.sources = Array.from(new Set(last.sources.concat(one.sources)));
    }
  }
  return runs;
}

// The letter as read with these stretches out of it, as removals.
export function asRemovals(read: string, runs: Match[]): Removal[] {
  let by = 0;
  return runs.map(({ start, end, put, sources }) => {
    const at = start + by;
    by += put.length - (end - start);
    return { start: at, end: at + put.length, original: read.slice(start, end), replacement: put, sources };
  });
}

// Tells where a place in the letter as read is in the letter with these out
// of it.
export function placesNow(removals: Removal[]): (index: number) => number {
  const stood = whereTheyStood(removals);
  return (index) => {
    // The last removal that starts before it.
    let low = 0;
    let high = stood.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (stood[middle].start < index) {
        low = middle + 1;
      } else {
        high = middle;
      }
    }
    if (low === 0) {
      return index;
    }
    return index < stood[low - 1].end ? removals[low - 1].end : index - stood[low - 1].end + removals[low - 1].end;
  };
}

// The replacements that turn a letter with some removals into the same one
// with others: where each was, as [start, end), and how long it is now. Last
// first, so the ones before stay where they were.
export function movesBetween(before: Removal[], after: Removal[]): [number, number, number][] {
  const key = (one: Removal): string => `${one.start}:${one.end}:${one.replacement}`;
  const was = whereTheyStood(before);
  const is = whereTheyStood(after);
  const keys = new Set(is.map(key));
  const both = new Set(was.map(key).filter((one) => keys.has(one)));
  const changed = was.concat(is).filter((one) => !both.has(key(one)));
  changed.sort((a, b) => a.start - b.start || a.end - b.end);
  const spans: [number, number][] = [];
  for (const one of changed) {
    const last = spans[spans.length - 1];
    if (last !== undefined && one.start < last[1]) {
      last[1] = Math.max(last[1], one.end);
    } else {
      spans.push([one.start, one.end]);
    }
  }
  const placeBefore = placesNow(before);
  const placeAfter = placesNow(after);
  return spans
    .map(([start, end]): [number, number, number] => [
      placeBefore(start),
      placeBefore(end),
      placeAfter(end) - placeAfter(start),
    ])
    .reverse();
}
