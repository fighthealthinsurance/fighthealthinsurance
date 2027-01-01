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
// Clearing or correcting an About you box puts nothing back but words like
// "a" and "the", since that could return a name to the letter unseen.

import { isOrdinaryWord } from "./label_words";
import {
  changedPart,
  type ChangedLetter,
  followTyping,
  type Match,
  movesBetween,
  placesNow,
  putAllBack,
  type Removal,
  sameLetter,
  spansOf,
  whereTheyStood,
} from "./letter_removals";
import { scrubLetter } from "./scrub_scrub";
import { getLocalStorageItemWithTTL, setLocalStorageItemWithTTL } from "./shared";
import { countPlaceholders, findTypedValues, type TypedValue, typedValue } from "./typed_value_pattern";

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
// Each different text that has come out, by what the letter said, and what
// it came out as last. The About you box it was typed in may say something
// else by the time it has to come out again.
let known = new Map<string, What>();
// The letter as this module last saw it.
let lastSeen = "";
let timer: ReturnType<typeof setTimeout> | undefined;

type What = Pick<Removal, "replacement" | "sources">;

// Where the put back texts are kept, so a reload does not take them out
// again. They are in the letter the browser keeps anyway. Under store_, which
// "Remember what I typed" clears.
const KEPT_KEY = "store_put_back";
let keptIsStored = false;

// Tells one letter from another without a second copy of it.
function fingerprint(text: string): string {
  let hash = 5381;
  for (let i = 0; i < text.length; i += 1) {
    hash = ((hash * 33) ^ text.charCodeAt(i)) >>> 0;
  }
  return `${text.length}:${hash}`;
}

function storeKept(): void {
  if (kept.length === 0 && !keptIsStored) {
    return;
  }
  keptIsStored = kept.length > 0;
  const texts = kept.map((text) => ({ text, was: known.get(text) }));
  try {
    setLocalStorageItemWithTTL(KEPT_KEY, JSON.stringify({ letter: fingerprint(lastSeen), texts }));
  } catch {
    // Full storage: remembered until the page is left.
  }
}

function restoreKept(): void {
  try {
    const stored = JSON.parse(getLocalStorageItemWithTTL(KEPT_KEY) ?? "null");
    if (stored === null || stored.letter !== fingerprint(lastSeen)) {
      return;
    }
    for (const { text, was } of stored.texts as { text: string; was?: What }[]) {
      kept.push(text);
      if (was !== undefined) {
        known.set(text, was);
      }
    }
    keptIsStored = true;
  } catch {
    // Not in a shape this page wrote.
  }
}

// Brings the removals up to date with what was typed since.
function catchUp(box: HTMLTextAreaElement): void {
  const now = box.value;
  if (now === lastSeen) {
    return;
  }
  removals = followTyping(lastSeen, now, removals);
  // Another letter: what was put back in the last one says nothing of it.
  if (!sameLetter(lastSeen, now)) {
    kept = [];
    known = new Map();
  }
  lastSeen = now;
  storeKept();
}

// The letter as it was read, with every detail in it. For finding who it is
// about, which the letter in the box may no longer say.
export function letterAsRead(box: HTMLTextAreaElement): string {
  if (letter !== box) {
    return box.value;
  }
  catchUp(box);
  return putAllBack(box.value, removals);
}

// Adds the text of a file to the end of the letter. That is not an edit of
// what is there, which it would look like together with the next keystroke.
export function whileAdding(add: () => void): void {
  if (letter === null) {
    add();
    return;
  }
  catchUp(letter);
  add();
  lastSeen = letter.value;
  historyIsOurs = true;
}

// Puts a changed letter in the box, with the scroll and the cursor where
// they were, and keeps it the way typing is kept. Both the letter that is
// there and the new one are the same as read.
function apply(box: HTMLTextAreaElement, changed: ChangedLetter): void {
  const moves = movesBetween(removals, changed.removals);
  removals = changed.removals;
  if (changed.text === box.value) {
    return;
  }
  const scrolled = box.scrollTop;
  const typing = document.activeElement === box;
  const cursor = [box.selectionStart, box.selectionEnd];
  box.value = changed.text;
  lastSeen = changed.text;
  historyIsOurs = true;
  for (const [start, end, length] of moves) {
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
  storeLetter(box);
}

function storeLetter(box: HTMLTextAreaElement): void {
  try {
    setLocalStorageItemWithTTL(box.id, box.value);
  } catch {
    // Full storage: the letter on the page is changed all the same.
  }
}

// Whether an About you box, rather than a label, is why this came out.
function wasTyped(one: Pick<Removal, "sources">): boolean {
  return one.sources.some((source) => source === "email" || source.startsWith("store_"));
}

// What is out of the letter goes out again whatever About you says now,
// except the ordinary words a half typed name took: "A" on the way to "Ann".
// Those stay out only while a box still says so.
function earlier(stood: Removal[]): Match[] {
  return stood
    .filter((one) => !(wasTyped(one) && isOrdinaryWord(one.original)))
    .map(({ start, end, replacement, sources }) => ({ start, end, put: replacement, sources, weak: true }));
}

// Takes out what can be found in the letter as read, and these.
function takeOutOf(box: HTMLTextAreaElement, read: string, these: Match[]): void {
  const changed = scrubLetter(read, kept, these);
  apply(box, changed);
  for (const one of removals) {
    known.set(one.original, one);
  }
  // One that came out in parts this time ("Ann Doe", first typed in one box)
  // is known by those from now on.
  const place = placesNow(removals);
  for (const one of these) {
    const now = changed.text.slice(place(one.start), place(one.end));
    const original = read.slice(one.start, one.end);
    if (now !== original && known.has(original) && countPlaceholders(now) > 0) {
      known.set(original, { ...(known.get(original) as What), replacement: now });
    }
  }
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
  takeOutOf(box, putAllBack(box.value, removals), earlier(whereTheyStood(removals)));
  storeKept();
  show();
}

function takeOutSoon(): void {
  if (timer !== undefined) {
    clearTimeout(timer);
  }
  timer = setTimeout(takeOutDetails, AFTER_THE_PRESS_MS);
}

// Where these texts are in the letter as read, to come out as they did
// before. IDs are left to their label: "55" alone may be anything.
function foundAgain(read: string, these: [string, What][]): Match[] {
  const values: [TypedValue, string][] = [];
  const sources: string[][] = [];
  for (const [original, one] of these) {
    const value = typedValue(original);
    if (value !== null && (wasTyped(one) || one.sources.includes("name"))) {
      values.push([value, one.replacement]);
      sources.push(one.sources);
    }
  }
  return findTypedValues(read, values).map(({ start, end, value }) => ({
    start,
    end,
    put: values[value][1],
    sources: sources[value],
    weak: true,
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
  const before = putAllBack(box.value, removals);
  apply(box, { text: before, removals: [] });
  try {
    work();
  } finally {
    // The model's reading of a page is not another letter, and its Undo
    // brings the old text back, so what is known, and what the person put
    // back, stay as they were.
    const now = box.value;
    lastSeen = now;
    const again = earlier(followTyping(before, now, stood));
    if (now !== before) {
      const [start, end] = changedPart(before, now).is;
      const typed = Array.from(known).filter(([text, one]) => wasTyped(one) && !isOrdinaryWord(text));
      again.push(...foundAgain(now, typed).filter((one) => one.start < end && one.end > start));
      if (!steppingBack) {
        undone = [];
        done = [];
      }
    }
    takeOutOf(box, now, again);
    storeLetter(box);
    storeKept();
    show();
  }
}

// ---- Undo in the letter box
//
// Setting the box's value, as every pass does, breaks the browser's undo:
// Ctrl+Z in the letter then does nothing there, or empties the box typed in
// last. So the person's edits are noted as they make them, and once a script
// has written to the box Ctrl+Z goes by these. Kept as they are in the letter
// as read, so undoing one brings back no detail that has come out since.
interface Step {
  at: number;
  was: string;
  now: string;
  when: number;
}
const MOST_STEPS = 200;
const ONE_STEP_MS = 1000;
let done: Step[] = [];
let undone: Step[] = [];
let historyIsOurs = false;
let steppingBack = false;

function noteStep(before: string, after: string): void {
  if (before === after) {
    return;
  }
  const { was, is } = changedPart(before, after);
  const step: Step = {
    at: was[0],
    was: before.slice(was[0], was[1]),
    now: after.slice(is[0], is[1]),
    when: Date.now(),
  };
  undone = [];
  const last = done[done.length - 1];
  const goesOn = last !== undefined && step.when - last.when < ONE_STEP_MS;
  if (goesOn && step.was === "" && step.now.length === 1 && step.at === last.at + last.now.length) {
    last.now += step.now;
    last.when = step.when;
  } else if (goesOn && step.now === "" && last.now === "" && step.at + step.was.length === last.at) {
    last.at = step.at;
    last.was = step.was + last.was;
    last.when = step.when;
  } else {
    done.push(step);
    done = done.slice(-MOST_STEPS);
  }
}

function stepBack(box: HTMLTextAreaElement, from: Step[], to: Step[]): void {
  const step = from.pop();
  if (step === undefined) {
    return;
  }
  const read = letterAsRead(box);
  if (read.slice(step.at, step.at + step.now.length) !== step.now) {
    return;
  }
  to.push({ at: step.at, was: step.now, now: step.was, when: 0 });
  steppingBack = true;
  try {
    withDetailsPutBack(() => {
      box.value = read.slice(0, step.at) + step.was + read.slice(step.at + step.now.length);
      // To the rest of the page it is an edit of the person's.
      box.dispatchEvent(new Event("input", { bubbles: true }));
    });
  } finally {
    steppingBack = false;
  }
  const cursor = placesNow(removals)(step.at + step.was.length);
  box.setSelectionRange(cursor, cursor);
}

function onKey(box: HTMLTextAreaElement, event: KeyboardEvent): void {
  const key = event.key.toLowerCase();
  if (!historyIsOurs || !(event.ctrlKey || event.metaKey) || event.altKey || (key !== "z" && key !== "y")) {
    return;
  }
  event.preventDefault();
  if (key === "y" || event.shiftKey) {
    stepBack(box, undone, done);
  } else {
    stepBack(box, done, undone);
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
      takeOutDetails();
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
      const was = known.get(original);
      const read = putAllBack(box.value, removals);
      const again = was === undefined ? [] : foundAgain(read, [[original, was]]);
      takeOutOf(box, read, earlier(whereTheyStood(removals)).concat(again));
      storeKept();
      show();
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
  // Ones with no record here: there when the page opened, or in a line the
  // person has edited since.
  const others = countPlaceholders(text) - countPlaceholders(removals.map((one) => one.replacement).join(" "));
  const removed =
    count > 0 ? `${count} personal ${count === 1 ? "detail" : "details"} removed from your letter.` : "";
  const already =
    others > 0 ? `${others} ${others === 1 ? "placeholder was" : "placeholders were"} already in your letter.` : "";
  const words = [removed, already].filter((one) => one !== "").join(" ") || "Nothing removed from your letter yet.";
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
  restoreKept();
  setupPanel();
  // At each edit, so each is followed on its own: two edits seen as one
  // would cover everything between them.
  box.addEventListener("input", () => {
    if (!steppingBack) {
      const before = putAllBack(lastSeen, removals);
      catchUp(box);
      noteStep(before, putAllBack(box.value, removals));
    }
  });
  box.addEventListener("keydown", (event) => onKey(box, event));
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
