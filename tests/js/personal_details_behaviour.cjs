'use strict';
// Drive the real compiled personal_details.ts over a fake About you step and
// report what the person would see. Driven by
// tests/parallel/test_personal_details_behaviour.py, one scenario per process.
//
//   node personal_details_behaviour.cjs <compiled personal_details.js> '<spec json>'
//
// The spec: letter and typed ({field id: value}) are there when the page sets
// up; steps are then done in turn, and the page is reported after each:
//   ["type", id, value]     type in a box and leave it, then a second passes
//   ["leave", id, value]    the same, reported at once
//   ["letter", text]        the letter box now holds this, with no event
//   ["edit", text]          the same, as typing: with an input event
//   ["submit"]              the document hears the form being sent
//   ["press", label, about] a button in the list, by its accessible name
//   ["swap", from, to]      the on-device model's pass: with every detail put
//                           back, `from` in the letter becomes `to`
//   ["append", text]        the text of a file is added to the letter
//   ["fill"]                About you is filled in from the letter as read
//   ["undo"], ["redo"]      Ctrl+Z and Ctrl+Y in the letter
// `stored` ({key: raw string}) is what the browser kept from an earlier visit;
// what it holds in the end is reported the same way.

const path = require('path');
const Module = require('module');
const {buildPage, install} = require(path.join(__dirname, 'fake_page.cjs'));

const [, , modulePath, specJson] = process.argv;
const spec = JSON.parse(specJson);

const page = buildPage(`
<form id="fuck_health_insurance_form">
  <textarea id="denial_text"></textarea>
  <input type="text" id="store_fname" />
  <input type="text" id="store_lname" />
  <input type="email" id="email" />
  <input type="text" id="store_street" />
  <input type="text" id="store_zip" />
  <span id="personal_details_status"></span>
  <button id="personal_details_review">Review</button>
  <div id="personal_details_panel">
    <p id="personal_details_title"></p>
    <ul id="personal_details_list"></ul>
    <button id="personal_details_close">Done</button>
  </div>
</form>`);
install(page);
const logs = [];
for (const level of ['debug', 'log', 'info', 'warn', 'error']) {
  console[level] = (...args) => logs.push(args.map(String).join(' '));
}
const store = new Map(Object.entries(spec.stored || {}));
global.window.localStorage = {
  getItem: (key) => (store.has(key) ? store.get(key) : null),
  setItem: (key, value) => store.set(key, String(value)),
  removeItem: (key) => store.delete(key),
};
// shared.js loads pdf.js, which this never reaches.
const load = Module._load;
Module._load = function (request, ...rest) {
  if (request === 'pdfjs-dist') return {GlobalWorkerOptions: {}};
  return load.call(this, request, ...rest);
};

const doc = page.document;
const box = doc.getElementById('denial_text');
box.dispatchEvent = (event) => box.dispatch(event.type, event);
box.value = spec.letter;
for (const input of doc.querySelectorAll('input')) {
  input.value = (spec.typed || {})[input.id] || '';
}

const edits = [];
const details = require(path.resolve(modulePath));
details.setupRemoval(box, (...edit) => edits.push(edit));

const list = doc.getElementById('personal_details_list');
function now() {
  const kept = store.get('denial_text');
  return {
    letter: box.value,
    stored: kept === undefined ? null : JSON.parse(kept).value,
    status: doc.getElementById('personal_details_status').textContent,
    review: doc.getElementById('personal_details_review').hidden !== true,
    rows: list.querySelectorAll('li').map((row) => row.textContent),
    fields: Object.fromEntries(doc.querySelectorAll('input').map((input) => [input.id, input.value])),
  };
}

const states = [now()];
for (const [what, one, two] of spec.steps || []) {
  if (what === 'type' || what === 'leave') {
    doc.getElementById(one).value = two;
    doc.getElementById(one).dispatch('change', {});
    if (what === 'type') page.clock.advance(1000);
  } else if (what === 'letter') {
    box.value = one;
  } else if (what === 'edit') {
    box.value = one;
    box.dispatch('input', {});
  } else if (what === 'submit') {
    for (const heard of page.documentListeners.submit) heard({});
  } else if (what === 'press') {
    const button = list.querySelector(`button[aria-label="${one}: ${two}"]`);
    if (!button) throw new Error('no such button: ' + one + ' ' + two);
    button.dispatch('click', {});
  } else if (what === 'swap') {
    details.withDetailsPutBack(() => {
      if (box.value.indexOf(one) < 0) throw new Error('not as it was read: ' + box.value);
      box.value = box.value.split(one).join(two);
    });
  } else if (what === 'append') {
    details.whileAdding(() => {
      box.value += one;
    });
  } else if (what === 'fill') {
    require(path.join(path.dirname(path.resolve(modulePath)), 'letter_details.js')).fillDetailsFromLetter(
      details.letterAsRead(box),
      () => undefined,
    );
    page.clock.advance(1000);
  } else if (what === 'undo' || what === 'redo') {
    let handled = false;
    const preventDefault = () => {
      handled = true;
    };
    box.dispatch('keydown', {key: what === 'undo' ? 'z' : 'y', ctrlKey: true, preventDefault});
    if (!handled) throw new Error('left to the browser: ' + what);
  } else {
    throw new Error('unknown step ' + what);
  }
  states.push(now());
}
process.stdout.write(JSON.stringify({states, edits, logs, store: Object.fromEntries(store)}) + '\n');
