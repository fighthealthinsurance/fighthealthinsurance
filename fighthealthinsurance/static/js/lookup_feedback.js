// Daily totals for a lookup, and its "Did this help?" thumbs
// (templates/partials/lookup_feedback.html, lookup_counts.py). Only the
// lookup's name and an event's name are sent: never what was typed or picked,
// and no cookie.
window.lookupFeedback = (lookup) => {
  const box = document.querySelector(`[data-lookup-feedback="${lookup}"]`);
  const quiet = { typing() {}, started() {}, finished() {}, failed() {} };
  if (!box) return quiet;
  const send = (event) => {
    fetch(box.dataset.url, { method: 'POST', credentials: 'omit', keepalive: true, body: new URLSearchParams({ lookup, event }) }).catch(() => {});
  };
  const sent = new Set();
  const once = (event) => { if (!sent.has(event)) { sent.add(event); send(event); } };

  // A search counts once the typing stops, so one name isn't counted per letter.
  const SETTLE = 1500;
  let waiting = null, timer, last = '';
  const settle = () => {
    clearTimeout(timer);
    if (waiting && waiting.search !== last) { last = waiting.search; send(waiting.event); }
    waiting = null;
  };
  window.addEventListener('pagehide', settle);

  const ask = box.querySelector('[data-ask]'), why = box.querySelector('[data-why]'), thanks = box.querySelector('[data-thanks]');
  const done = () => { ask.hidden = true; why.hidden = true; thanks.hidden = false; thanks.focus(); };
  box.querySelectorAll('button[data-event]').forEach((button) => {
    button.addEventListener('click', () => {
      const event = button.dataset.event;
      once(event);
      if (event !== 'down') { done(); return; }
      ask.hidden = true;
      why.hidden = false;
      why.focus();
    });
  });

  const drop = () => { clearTimeout(timer); waiting = null; };

  return {
    // More was typed, so a search still waiting to be counted was half typed.
    typing: drop,
    started() { drop(); once('started'); },
    // `search` stays in this page. It only tells a new search from a repeat.
    // Empty means someone is browsing a list, so no match is counted.
    finished(found, search) {
      box.hidden = false;
      drop();
      if (!search) return;
      waiting = { event: found ? 'found' : 'none', search };
      timer = setTimeout(settle, SETTLE);
    },
    failed() { once('error'); },
  };
};

// A lookup's status line. A bold lead makes it a box, so an answer with no
// results under it can't be missed; without one it is the usual small note.
window.lookupStatus = (node, lead, rest, tone, link) => {
  node.className = lead ? `fhi-notice fhi-notice-${tone}` : 'dw-note';
  node.replaceChildren();
  if (lead) {
    const b = document.createElement('b');
    b.textContent = lead;
    node.append(b, ' ');
  }
  node.append(rest);
  if (link) {
    const a = document.createElement('a');
    a.href = link.href;
    a.textContent = link.text;
    node.append(' ', a, '.');
  }
};
