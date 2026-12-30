// The state picker on Who owns your care: redraws the owner-type bars and
// table from the rows the page already carries. No request is made.
document.addEventListener('DOMContentLoaded', () => {
  const data = document.getElementById('owner-types-data');
  const pick = document.getElementById('oc-place');
  if (!data || !pick) return;
  const places = JSON.parse(data.textContent);
  const at = (row, path) => path.split('.').reduce((v, k) => (v == null ? v : v[k]), row);
  const draw = () => {
    // A place the page doesn't carry is never drawn as another one.
    if (!places[pick.value]) pick.value = 'US';
    const place = places[pick.value];
    const name = pick.options[pick.selectedIndex].text;
    document.querySelectorAll('[data-oc-place]').forEach((el) => { el.textContent = name; });
    document.querySelectorAll('[data-oc-kind]').forEach((box) => {
      const row = place[box.dataset.ocKind];
      box.querySelectorAll('[data-oc]').forEach((el) => {
        const value = at(row, el.dataset.oc);
        el.textContent = value == null ? '' : value;
      });
      box.querySelectorAll('[data-oc-grow]').forEach((el) => {
        const width = Number(at(row, el.dataset.ocGrow) || 0);
        el.style.flexGrow = width;
        el.hidden = width === 0;
      });
      box.querySelectorAll('[data-oc-part]').forEach((el) => {
        // The hatched part is a share of the for-profit segment it sits in.
        const whole = Number(at(row, 'types.2.width') || 0);
        const part = Number(at(row, 'sign.width') || 0);
        el.style.width = whole ? `${(100 * part) / whole}%` : '0';
      });
      box.querySelectorAll('[data-oc-empty]').forEach((el) => { el.hidden = row.providers !== '0'; });
    });
  };
  pick.addEventListener('change', draw);
  // Off in the page until this handler is here to answer it.
  pick.disabled = false;
  draw();
});

// The provider lookup: one state's file at a time, from static/owner_lookup/.
// Every string from a file goes in with textContent.
document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('owner-form');
  if (!form) return;
  const $ = (id) => document.getElementById(id);
  const state = $('owner-state'), kind = $('owner-kind'), name = $('owner-name'), status = $('owner-status'), out = $('owner-results');
  const KINDS = { N: 'Nursing home', H: 'Hospital', C: 'Hospice', A: 'Home health agency' };
  const TYPES = { G: ['Government', 'oc-g'], N: ['Nonprofit', 'oc-n'], P: ['For-profit', 'oc-f'], U: ['Unclear', 'oc-o'], D: ['Not given', 'oc-o'] };
  const MAX = 40;
  const feedback = window.lookupFeedback('owners');
  const say = (lead, rest, tone) => window.lookupStatus(status, lead, rest, tone);
  const files = new Map();
  const load = (st) => {
    if (!files.has(st)) {
      files.set(st, fetch(`${form.dataset.src}${st}.json?v=${form.dataset.version}`).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); }));
    }
    return files.get(st);
  };
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
  const show = (data) => {
    out.replaceChildren();
    const words = name.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const hits = data.providers.filter(([k, n, c]) => (!kind.value || k === kind.value) && words.every((w) => `${n} ${c}`.toLowerCase().includes(w)));
    feedback.finished(hits.length > 0, words.length ? [state.value, kind.value, ...words].join(' ') : '');
    if (!hits.length) {
      const typed = name.value.trim();
      const lead = `No match${typed ? ` for "${typed}"` : ''} in ${state.selectedOptions[0].text}.`;
      say(lead, `Try fewer words or the legal name${kind.value ? ', or all four kinds' : ''}. Doctors\u2019 offices and clinics aren\u2019t in this list.`, 'info');
      return;
    }
    const when = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
    const dates = [...new Set(Object.values(data.as_of).map(when))].join(' and ');
    const count = hits.length > MAX ? `Showing the first ${MAX} of ${hits.length.toLocaleString()}, A to Z. Add a name or city to narrow it.` : `${hits.length} ${hits.length === 1 ? 'match' : 'matches'}.`;
    say('', `${count} Medicare records from ${dates}.`);
    for (const [k, n, c, t, sign, , ccn] of hits.slice(0, MAX)) {
      const li = el('li', 'oc-hit');
      // A provider number shows only where two records share this name and city.
      li.append(el('h4', '', n), el('p', 'dw-note', `${KINDS[k]}, ${c}, ${state.value}${ccn ? `. Medicare provider number ${ccn}` : ''}`));
      const type = el('p', 'oc-type');
      type.append(el('i', TYPES[t][1]), el('span', '', t === 'U' || t === 'D' ? `Owner type: ${TYPES[t][0].toLowerCase()} on the record` : `${TYPES[t][0]} on its Medicare record`));
      li.append(type);
      if (sign) {
        const p = el('p', '', 'Shows a sign of private equity in our sources. ');
        const a = el('a', '', 'See the detail');
        a.href = form.dataset.detail;
        p.append(a, '.');
        li.append(p);
      } else if (k === 'N') {
        li.append(el('p', 'dw-note', 'Private equity signs: not assessed for nursing homes.'));
      } else {
        li.append(el('p', 'dw-note', 'No sign of private equity found in our sources. That doesn\u2019t mean there is none.'));
      }
      out.append(li);
    }
  };
  const run = () => {
    if (!state.value) { out.replaceChildren(); say('', 'Pick a state, then type a name or city.'); return; }
    // Results for the last search go at once, so they never sit under a new state.
    out.replaceChildren();
    say('', 'Loading the list.');
    const st = state.value;
    feedback.started();
    load(st).then((data) => { if (state.value === st) show(data); }, () => {
      files.delete(st);
      feedback.failed();
      // An old state's failure must not write over the current state's results.
      if (state.value === st) say('The list didn\u2019t load.', 'Reload the page to try again.', 'warning');
    });
  };
  let timer;
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    clearTimeout(timer);
    run();
    if (!state.value) { say('Pick a state first.', 'Then we can search for a name or city.', 'warning'); state.focus(); }
  });
  state.addEventListener('change', run);
  kind.addEventListener('change', run);
  name.addEventListener('input', () => { feedback.typing(); clearTimeout(timer); timer = setTimeout(run, 250); });
});
