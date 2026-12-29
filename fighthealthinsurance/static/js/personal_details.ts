// Takes the personal details out of the letter without being asked, says how
// many came out, and lets the person see each one and put it back
// (partials/personal_details_removed.html). It used to be a button, and a
// letter whose sender never pressed it was sent with their name in it.
//
// It runs when an About you box or the letter box changes (on leaving it,
// not at each key: a first name half typed is a different name), when a file
// has been read, when the page opens with a letter in it, and always just
// before the form is sent. scrub_scrub.ts decides what comes out.
//
// What the person puts back stays: that text is not taken out again until
// they ask for it, or until most of the letter is replaced by another one.
// Clearing or correcting an About you box puts nothing back, since that
// could return a name to the letter unseen.

import {
  changedPart,
  type ChangedLetter,
  type Edit,
  followTyping,
  putBack,
  replaceAs,
  type Removal,
  spansOf,
  takeOut,
  whereTheyStood,
} from "./letter_removals";
import { scrubLetter, typedEdits } from "./scrub_scrub";
import { setLocalStorageItemWithTTL } from "./shared";
import { type TypedValue, typedValue, typedValueRuns } from "./typed_value_pattern";

// Called for each stretch of the letter this changes: where it was, how long
// it is now, and the whole letter after.
type EditListener = (start: number, end: number, length: number, value: string) => void;

// Leaving a box is the press that lands on the next control. The letter and
// the status line change once that press is over, so nothing moves under it.
const AFTER_THE_PRESS_MS = 300;

// How many of the places a text stood are shown, and how much around each.
const PLACES_SHOWN = 2;
const CONTEXT_CHARACTERS = 30;

const WHAT_IT_IS: Record<string, string> = {
  store_fname: "the first name you typed",
  store_lname: "the last name you typed",
  store_street: "the street address you typed",
  store_zip: "the ZIP code you typed",
  email: "the email you typed",
  name: "a name, going by the word before it",
  subscriber_id: "a subscriber ID, going by the words before it",
  group_id: "a group number, going by the words before it",
};

let letter: HTMLTextAreaElement | null = null;
let onEdit: EditListener = () => undefined;
let removals: Removal[] = [];
// Texts the person put back.
let kept: string[] = [];
// Each different text that was put back, by the person or for the on-device
// model's pass, and what it came out as. The About you box it was typed in
// may say something else by the time it has to come out again.
let known: Removal[] = [];
// The letter as this module last saw it.
let lastSeen = "";
let timer: ReturnType<typeof setTimeout> | undefined;

// Brings the removals up to date with what was typed since.
function catchUp(box: HTMLTextAreaElement): void {
  const now = box.value;
  if (now === lastSeen) {
    return;
  }
  removals = followTyping(lastSeen, now, removals);
  // Another letter: what was put back in the last one says nothing of it.
  if (!sharesHalf(lastSeen, now)) {
    kept = [];
    known = [];
  }
  lastSeen = now;
}

// Whether at least half of the text before is still at the start or the end
// of the text after.
function sharesHalf(before: string, after: string): boolean {
  const shortest = Math.min(before.length, after.length);
  let same = 0;
  while (same < shortest && before[same] === after[same]) {
    same += 1;
  }
  let tail = 0;
  while (tail < shortest - same && before[before.length - 1 - tail] === after[after.length - 1 - tail]) {
    tail += 1;
  }
  return (same + tail) * 2 >= before.length;
}

// Puts a changed letter in the box, with the scroll and the cursor where
// they were, and keeps it the way typing is kept.
function apply(box: HTMLTextAreaElement, changed: ChangedLetter): void {
  removals = changed.removals;
  if (changed.text === box.value) {
    return;
  }
  const scrolled = box.scrollTop;
  const typing = document.activeElement === box;
  const cursor = [box.selectionStart, box.selectionEnd];
  box.value = changed.text;
  lastSeen = changed.text;
  for (const [start, end, length] of changed.moves) {
    onEdit(start, end, length, changed.text);
    for (const i of [0, 1]) {
      if (cursor[i] >= end) {
        cursor[i] += length - (end - start);
      } else if (cursor[i] > start) {
        cursor[i] = start + length;
      }
    }
  }
  if (typing) {
    box.setSelectionRange(cursor[0], cursor[1]);
  }
  box.scrollTop = scrolled;
  try {
    setLocalStorageItemWithTTL(box.id, changed.text);
  } catch {
    // Full storage: the letter on the page is changed all the same.
  }
}

// What a removed text comes out as, going by About you now, where that is
// something else. A last name first typed in the first name box is out as
// {{FIRST_NAME}}, and the finished appeal would have the first name there.
function asTypedNow(one: Removal): { put: string; sources: string[] } | null {
  const found = typedEdits(one.original);
  const whole = found.length === 1 && found[0].start === 0 && found[0].end === one.original.length;
  return whole && found[0].put !== one.replacement ? found[0] : null;
}

// Takes out what can be found now.
export function takeOutDetails(): void {
  if (timer !== undefined) {
    clearTimeout(timer);
    timer = undefined;
  }
  const box = letter;
  if (box === null) {
    return;
  }
  catchUp(box);
  apply(box, replaceAs(box.value, removals, asTypedNow));
  apply(box, scrubLetter(box.value, removals, kept));
  show();
}

function takeOutSoon(): void {
  if (timer !== undefined) {
    clearTimeout(timer);
  }
  timer = setTimeout(takeOutDetails, AFTER_THE_PRESS_MS);
}

function remember(these: Removal[]): void {
  for (const one of these) {
    if (!known.some((other) => other.original === one.original && other.replacement === one.replacement)) {
      known.push(one);
    }
  }
}

// Where these texts stand in the letter, to come out as they did before. Not
// inside something About you has now ("Doe" in the street "5 Doe St"): that
// comes out whole, in the pass that follows.
function foundAgain(text: string, these: Removal[]): Edit[] {
  const values: [TypedValue, string][] = [];
  const sources: string[][] = [];
  for (const one of these) {
    const value = typedValue(one.original);
    if (value !== null) {
      values.push([value, one.replacement]);
      sources.push(one.sources);
    }
  }
  const leaveIn = spansOf(text, kept).concat(
    typedEdits(text, kept).map((run): [number, number] => [run.start, run.end]),
  );
  return typedValueRuns(text, values)
    .filter((run) => !leaveIn.some(([from, to]) => from <= run.start && run.end <= to))
    .map((run) => ({
      start: run.start,
      end: run.end,
      put: run.placeholders.join(" "),
      sources: run.values.flatMap((value) => sources[value]),
    }));
}

// Does something to the letter as it was read, with every detail back in it
// for that moment, and takes them out again after. For the on-device model's
// pass, which looks for exactly the text it put there (scrub.ts).
//
// What was out goes out again whatever About you says now: where it stood,
// and wherever it is in the text the work put in.
export function withDetailsPutBack(work: () => void): void {
  const box = letter;
  if (box === null) {
    work();
    return;
  }
  catchUp(box);
  const stood = whereTheyStood(removals);
  remember(removals);
  apply(box, putBack(box.value, removals, () => true));
  const before = box.value;
  try {
    work();
  } finally {
    const now = box.value;
    const again: Edit[] = followTyping(before, now, stood).map((one) => ({
      start: one.start,
      end: one.end,
      put: one.replacement,
      sources: one.sources,
    }));
    if (now !== before) {
      const [start, end] = changedPart(before, now).is;
      const inTheNewText = foundAgain(now, known).filter(
        (run) =>
          run.start < end && run.end > start && !again.some((one) => one.start < run.end && one.end > run.start),
      );
      again.push(...inTheNewText);
      again.sort((a, b) => a.start - b.start);
    }
    // The model's reading of a page is not another letter, and its Undo
    // brings the old text back, so what is known, and what the person put
    // back, stay as they were.
    const still = { known, kept };
    catchUp(box);
    ({ known, kept } = still);
    apply(box, takeOut(now, [], again));
    takeOutDetails();
  }
}

function times(count: number): string {
  return count === 1 ? "" : ` (${count} times)`;
}

function why(group: Removal[]): string {
  const reasons = new Set(group.flatMap((one) => one.sources).map((id) => WHAT_IT_IS[id] ?? "something you typed"));
  return "Matched " + Array.from(reasons).join(" and ") + ".";
}

function element(tag: string, className: string, text = ""): HTMLElement {
  const made = document.createElement(tag);
  made.className = className;
  if (text !== "") {
    made.textContent = text;
  }
  return made;
}

function rowButton(label: string, about: string, run: () => void): HTMLElement {
  const button = element("button", "fhi-button fhi-button-secondary fhi-button-small", label);
  button.setAttribute("type", "button");
  button.setAttribute("aria-label", `${label}: ${about}`);
  button.addEventListener("click", () => {
    run();
    // The row that was pressed is gone, so the focus goes to the heading
    // rather than to the top of the page.
    document.getElementById("personal_details_title")?.focus();
  });
  return button;
}

// The line of the letter around a removal, with what stood there marked.
function place(text: string, one: Removal): HTMLElement {
  const from = Math.max(0, one.start - CONTEXT_CHARACTERS);
  const to = Math.min(text.length, one.end + CONTEXT_CHARACTERS);
  const line = element("p", "fhi-note");
  line.appendChild(document.createTextNode((from > 0 ? "…" : "") + text.slice(from, one.start)));
  line.appendChild(element("mark", "", one.original));
  line.appendChild(document.createTextNode(text.slice(one.end, to) + (to < text.length ? "…" : "")));
  return line;
}

function removedRow(text: string, original: string, group: Removal[]): HTMLElement {
  const row = element("li", "fhi-removed-row");
  const said = element("div", "fhi-removed-said");
  const title = element("p", "fhi-removed-title");
  title.appendChild(element("strong", "", original));
  title.appendChild(document.createTextNode(` is now ${group[0].replacement}${times(group.length)}`));
  said.appendChild(title);
  said.appendChild(element("p", "fhi-hint", why(group)));
  for (const one of group.slice(0, PLACES_SHOWN)) {
    said.appendChild(place(text, one));
  }
  row.appendChild(said);
  row.appendChild(
    rowButton("Put back", original, () => {
      const box = letter;
      if (box === null) {
        return;
      }
      catchUp(box);
      kept.push(original);
      remember(group);
      apply(box, putBack(box.value, removals, (one) => one.original === original));
      show();
    }),
  );
  return row;
}

function keptRow(original: string): HTMLElement {
  const row = element("li", "fhi-removed-row");
  const said = element("p", "fhi-removed-said");
  said.appendChild(element("strong", "", original));
  said.appendChild(document.createTextNode(" was put back, and will be sent with the letter."));
  row.appendChild(said);
  row.appendChild(
    rowButton("Remove again", original, () => {
      const box = letter;
      if (box === null) {
        return;
      }
      catchUp(box);
      kept = kept.filter((one) => one !== original);
      const these = known.filter((one) => one.original === original);
      const clear = foundAgain(box.value, these).filter(
        (run) => !removals.some((one) => one.start < run.end && one.end > run.start),
      );
      apply(box, takeOut(box.value, removals, clear));
      takeOutDetails();
    }),
  );
  return row;
}

// The line under About you, and the list it opens.
function show(): void {
  const status = document.getElementById("personal_details_status");
  const review = document.getElementById("personal_details_review");
  const list = document.getElementById("personal_details_list");
  if (letter === null || status === null || review === null || list === null) {
    return;
  }
  const text = letter.value;
  const putBackHere = kept.filter((one) => spansOf(text, [one]).length > 0);
  const count = removals.length;
  const words =
    count > 0
      ? `${count} personal ${count === 1 ? "detail" : "details"} removed from your letter.`
      : "Nothing removed from your letter yet.";
  // A live region: the same words again are not read out again.
  if (status.textContent !== words) {
    status.textContent = words;
  }
  review.hidden = count === 0 && putBackHere.length === 0;
  const groups = new Map<string, Removal[]>();
  for (const one of removals) {
    groups.set(one.original, (groups.get(one.original) ?? []).concat(one));
  }
  list.textContent = "";
  groups.forEach((group, original) => list.appendChild(removedRow(text, original, group)));
  putBackHere.forEach((original) => list.appendChild(keptRow(original)));
}

// The list is a popover where the browser has them (it closes on Escape and
// on a press outside it) and shows in the page, under the button, where not.
function setupPanel(): void {
  const panel = document.getElementById("personal_details_panel");
  const review = document.getElementById("personal_details_review");
  const close = document.getElementById("personal_details_close");
  if (panel === null || review === null || close === null) {
    return;
  }
  const popover = typeof panel.showPopover === "function";
  if (popover) {
    panel.setAttribute("popover", "auto");
    panel.hidden = false;
  }
  review.addEventListener("click", () => {
    if (letter !== null) {
      catchUp(letter);
    }
    show();
    if (popover) {
      panel.showPopover();
    } else {
      panel.hidden = false;
    }
    document.getElementById("personal_details_title")?.focus();
  });
  close.addEventListener("click", () => {
    if (popover) {
      panel.hidePopover();
    } else {
      panel.hidden = true;
    }
    review.focus();
  });
}

// Called once the page has put back what this browser kept.
export function setupRemoval(box: HTMLTextAreaElement, listener: EditListener): void {
  letter = box;
  onEdit = listener;
  lastSeen = box.value;
  setupPanel();
  // At each edit, so each is followed on its own: two edits seen as one
  // would cover everything between them.
  box.addEventListener("input", () => catchUp(box));
  box.addEventListener("change", takeOutSoon);
  document.querySelectorAll("input").forEach((input) => {
    if (input.id.startsWith("store_") || input.id === "email") {
      input.addEventListener("change", takeOutSoon);
    }
  });
  // Before every form's own submit listeners, which copy or check the
  // letter: the terms page's second form carries it too.
  document.addEventListener("submit", takeOutDetails, true);
  takeOutDetails();
}
