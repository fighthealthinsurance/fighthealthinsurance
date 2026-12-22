// The state picker on Who owns your care: redraws the owner-type bars and
// table from the rows the page already carries. No request is made.
document.addEventListener('DOMContentLoaded', () => {
  const data = document.getElementById('owner-types-data');
  const pick = document.getElementById('oc-place');
  if (!data || !pick) return;
  const places = JSON.parse(data.textContent);
  const at = (row, path) => path.split('.').reduce((v, k) => (v == null ? v : v[k]), row);
  const draw = () => {
    const place = places[pick.value] || places.US;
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
