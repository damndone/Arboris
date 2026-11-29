// Independent observer of a native pointer event and what the app actually rendered.
// The Python driver supplies spec and sends each pointer/wheel input through Chromium.
(spec => {
  const state = { start: null, ready: null, wheel: null };
  const button = document.querySelector('[data-testid="workspace-view-table"]');
  if (!button || button.getAttribute('aria-selected') === 'true' ||
      document.querySelector('[data-testid="view-table"]')) throw Error("Expected project Home before Tables");
  const center = el => {
    const r = el.getBoundingClientRect();
    return {x: r.left + r.width / 2, y: r.top + r.height / 2};
  };
  const visible = el => {
    const p = center(el);
    return el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) &&
      el.contains(document.elementFromPoint(p.x, p.y));
  };
  if (!visible(button)) throw Error("Tables tab is occluded");
  const format = value => {
    const n = Math.abs(value);
    if (value === 0) return '0';
    if (n >= 1000) return value.toLocaleString('en-US', {maximumFractionDigits: 0});
    if (n < .0001) {
      const [mantissa, exponent] = value.toExponential(2).split('e');
      return Number(mantissa) + 'e' + Number(exponent);
    }
    return String(Number(value.toPrecision(4)));
  };
  let lastVisible = false;
  function check() {
    const view = document.querySelector('[data-testid="view-table"]');
    const section = view?.querySelector('[data-run-id="' + CSS.escape(spec.run) + '"] [data-testid="table-view-coefficients"]');
    const rows = section?.querySelectorAll('tbody tr') ?? [];
    const row = Array.from(rows).find(r => (r.cells[0].title || r.cells[0].textContent) === spec.term);
    if (row && section.innerText.includes(spec.model + ' ·') &&
        row.cells[1].textContent === format(spec.estimate) && row.cells[2].textContent === format(spec.se)) {
      const readable = Array.from(row.cells).slice(0, 3).every(visible);
      if (readable && lastVisible) {
        state.ready = {time: performance.now(), cells: Array.from(row.cells).slice(0, 3).map(c => c.innerText)};
        state.wheel = null;
        return;
      }
      lastVisible = readable;
      const area = view.getBoundingClientRect(), target = center(row.cells[1]);
      const y = Math.min(area.bottom, innerHeight) - Math.min(120, area.height / 3);
      // If clipped, ask the driver for a user wheel gesture within this pane.
      state.wheel = readable ? null : {x: Math.min(area.right - 15, Math.max(area.left + 15, target.x)),
        y, deltaY: Math.sign(target.y - y) * Math.min(500, Math.max(60, Math.abs(target.y - y)))};
    } else {
      lastVisible = false;
      state.wheel = null;
    }
    requestAnimationFrame(check);
  }
  document.addEventListener('pointerdown', e => {
    if (!e.isTrusted || !button.contains(e.target)) return;
    state.start = performance.now();
    requestAnimationFrame(check);
  }, {capture: true, once: true});
  window.__arborisDiagnostic = state;
  return center(button);
})
