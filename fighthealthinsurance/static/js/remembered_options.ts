// Keeps the optional choices on the intake pages (partials/optional_choices.html)
// across going back, forward or coming back later: under the same "Remember
// what I typed" setting, and for the same 24 hours, as the text fields.
//
// Only controls marked data-remember="option" are kept. The boxes a person
// has to agree to are not marked, and must not be: those are asked each time.
//
// A control marked data-kept="server" already holds what the server has for
// this case or this submission, so it is saved from but not written over.

import { getLocalStorageItemWithTTL, setLocalStorageItemWithTTL } from "./shared";

// "store_" so clearFormData forgets these with the rest.
const KEY_PREFIX = "store_option_";

type Option = HTMLInputElement | HTMLSelectElement;

function isTickBox(option: Option): option is HTMLInputElement {
  return option.type === "checkbox";
}

function keep(option: Option): void {
  const value = isTickBox(option) ? (option.checked ? "on" : "off") : option.value;
  try {
    setLocalStorageItemWithTTL(KEY_PREFIX + option.id, value);
  } catch {
    // Full storage: the choice still counts on this page.
  }
}

export function rememberOptions(): void {
  const options = document.querySelectorAll<Option>('[data-remember="option"]');
  for (let i = 0; i < options.length; i++) {
    const option = options[i];
    option.addEventListener("change", () => keep(option));
    const kept = getLocalStorageItemWithTTL(KEY_PREFIX + option.id);
    if (kept === null || option.getAttribute("data-kept") === "server") {
      continue;
    }
    if (isTickBox(option)) {
      option.checked = kept === "on";
    } else {
      option.value = kept;
    }
  }
}
