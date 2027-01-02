// The health history page's file button: photos, PDFs or Word files of medical records
// are read on this device (scrub_ocr.ts, as the denial letter is on the scan
// page) and their text put in the box for the person to check and cut down.
// The file itself is never sent; its input has no name (letter_box_pick.html).

import { takeOutForGood } from "./personal_details";
import { isReadable, recognize } from "./scrub_ocr";
import { getLocalStorageItemWithTTL } from "./shared";

const MAX_FILE_BYTES = 20 * 1024 * 1024;
// Past this the page suggests cutting the text down: the models read only so
// much of the history, from the top.
const LONG_TEXT_CHARS = 20_000;
// Past this no more is added. It is more than any model reads, and a much
// bigger form would be refused by the server with everything typed in it.
const MAX_TEXT_CHARS = 200_000;

// What the scan page kept in this browser about the person, by storage key.
const KNOWN_DETAIL_KEYS = ["store_fname", "store_lname", "store_street", "store_zip", "email"];

function knownDetails(): (string | null)[] {
  return KNOWN_DETAIL_KEYS.map((key) => getLocalStorageItemWithTTL(key));
}

// Puts text in the box the way typing does, so this browser keeps it
// (formPersistence.ts).
function fill(textarea: HTMLTextAreaElement, text: string): void {
  textarea.value = text;
  textarea.dispatchEvent(new Event("input", { bubbles: true }));
}

// Remove personal details, for text typed or pasted in; a file's text has
// been through the same already.
function scrub(textarea: HTMLTextAreaElement): void {
  const known = knownDetails();
  const cleaned = takeOutForGood(textarea.value, known);
  const changed = cleaned !== textarea.value;
  if (changed) {
    fill(textarea, cleaned);
  }
  const parts = [
    changed
      ? "We took out the personal details we found. Check the text for anything we missed."
      : "We didn't find any personal details to take out. Check the text yourself too.",
  ];
  if (!known.some((value) => value)) {
    parts.push("This browser didn't keep your name or address from the last page, so take those out yourself.");
  }
  say(parts.join(" "));
}

// How many selections are still being read; a second can be added meanwhile.
let reading = 0;
let warnedStillReading = false;

function say(message: string): void {
  const status = document.getElementById("records_status");
  if (!status) return;
  status.textContent = message;
  status.hidden = message === "";
}

// What to tell the person once everything chosen has been read.
function verdict(added: boolean, problems: string[], length: number): string {
  const parts = problems.slice();
  if (added) {
    parts.push("Your records are in the box below. Check the text and delete anything that isn't about this denial.");
  }
  if (length > MAX_TEXT_CHARS) {
    parts.push("There was too much text to add it all.");
  }
  if (length > LONG_TEXT_CHARS) {
    parts.push("This is a lot of text, and our AI may not read all of it. Keep the parts that matter most, and put them first.");
  }
  return parts.join(" ");
}

async function readRecords(input: HTMLInputElement, textarea: HTMLTextAreaElement): Promise<void> {
  const files = Array.from(input.files ?? []);
  // So the same file can be chosen again.
  input.value = "";
  if (files.length === 0) return;

  const known = knownDetails();
  const problems: string[] = [];
  let added = false;
  let full = false;
  const addText = (text: string): void => {
    const cleaned = takeOutForGood(text, known).trim();
    if (cleaned === "" || full) return;
    const separator = textarea.value.trim() === "" ? "" : "\n\n";
    if (textarea.value.length + separator.length + cleaned.length > MAX_TEXT_CHARS) {
      full = true;
      return;
    }
    fill(textarea, textarea.value.trimEnd() + separator + cleaned);
    added = true;
  };

  reading += 1;
  say("We're reading your records. The text will appear in the box below.");
  try {
    for (const file of files) {
      if (!isReadable(file)) {
        problems.push(`${file.name} isn't a PDF, an image or a Word .docx file, so we didn't read it. Save it as one of those, or paste the text.`);
        continue;
      }
      if (file.size > MAX_FILE_BYTES) {
        problems.push(`${file.name} is over 20MB, so we didn't read it.`);
        continue;
      }
      let found = false;
      try {
        await recognize(file, (text) => {
          found = found || text.trim() !== "";
          addText(text);
        });
      } catch (error) {
        // Not the file's name: it can hold the person's.
        console.error("Could not read a records file:", (error as Error)?.name);
        problems.push(
          found
            ? `We could only read part of ${file.name}.`
            : `We couldn't read ${file.name}. Try a clearer photo or another copy, or paste the text.`,
        );
        continue;
      }
      if (!found) {
        problems.push(`We didn't find any text in ${file.name}. Try a clearer photo, or paste the text.`);
      }
    }
  } finally {
    reading -= 1;
    if (reading === 0) {
      warnedStillReading = false;
      say(verdict(added, problems, full ? MAX_TEXT_CHARS + 1 : textarea.value.length));
    }
  }
}

function setUp(): void {
  const input = document.getElementById("uploader") as HTMLInputElement | null;
  const textarea = document.getElementById("health_history") as HTMLTextAreaElement | null;
  if (!input || !textarea) return;
  input.addEventListener("change", () => {
    void readRecords(input, textarea);
  });
  document.getElementById("scrub-2")?.addEventListener("click", () => scrub(textarea));
  // Next while a file is being read would leave its text behind. The first
  // press says so; a second goes on without the rest, since a long scan can
  // take minutes and this step is optional.
  textarea.form?.addEventListener("submit", (event) => {
    if (reading > 0 && !warnedStillReading) {
      event.preventDefault();
      warnedStillReading = true;
      say("We're still reading your records. Wait for the text to appear, or press Next again to go on without the rest.");
      document.getElementById("records_status")?.scrollIntoView({ block: "center" });
    }
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", setUp);
} else {
  setUp();
}
