/* d09-datadesk genre script. A table too wide for the text column steps out to the chart
   width, as wide tables do on a news page; on long tables the head row follows the reader down
   the table (the table sits in a sideways scroll box, so position: sticky cannot do it). */
const tableFigs = Array.prototype.slice.call(document.querySelectorAll('figure.c-tablefig'));
function widen() {
  for (const f of tableFigs) {
    const s = f.querySelector(':scope > .c-scroll');
    if (!s) continue;
    f.classList.remove('d09-wide');
    if (s.scrollWidth > s.clientWidth + 1) f.classList.add('d09-wide');
  }
}
widen();
if (document.fonts && document.fonts.ready) document.fonts.ready.then(widen);
let lastW = window.innerWidth;
window.addEventListener('resize', function () {
  if (window.innerWidth !== lastW) { lastW = window.innerWidth; widen(); }
});

const longTables = Array.prototype.slice.call(document.querySelectorAll('table.c-table'))
  .filter(function (t) {
    return t.tHead && t.tBodies[0] && t.tBodies[0].rows.length > 12 && !t.closest('details');
  });
function stickHeads() {
  for (const t of longTables) {
    const r = t.getBoundingClientRect();
    const head = t.tHead;
    const rows = t.tBodies[0].rows;
    const room = r.height - head.offsetHeight - rows[rows.length - 1].offsetHeight;
    let y = Math.max(0, Math.min(Math.ceil(-r.top), room));
    if (r.bottom < 0 || r.top > window.innerHeight) y = 0;
    head.style.transform = y > 0 ? 'translateY(' + y + 'px)' : '';
    head.classList.toggle('d09-stuck', y > 0);
  }
}
let queued = false;
function onScroll() {
  if (!queued) {
    queued = true;
    window.requestAnimationFrame(function () { queued = false; stickHeads(); });
  }
}
if (longTables.length) {
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll);
  stickHeads();
}
