/* d04-swiss genre script: a running head (current part and section, shown once the title
   block has scrolled away) and a repeating head row on long tables. Text is copied from the
   page's own headings; nothing is written here. */
const doc = document;
const rh = doc.querySelector('.d04-runhead');
const rhPart = rh ? rh.querySelector('.d04-rh-part') : null;
const rhSec = rh ? rh.querySelector('.d04-rh-sec') : null;
const titleBlock = doc.querySelector('.c-titleblock');
const parts = Array.prototype.slice.call(doc.querySelectorAll('section.c-level-1'));

function fill(el, h) {
  if (!el) return;
  el.textContent = '';
  if (!h) return;
  const n = h.getAttribute('data-number');
  if (n) {
    const s = doc.createElement('span');
    s.className = 'd04-rh-n';
    s.textContent = n;
    el.appendChild(s);
  }
  const t = h.querySelector('.c-title');
  el.appendChild(doc.createTextNode(t ? t.textContent : h.textContent));
}

let lastPart = null, lastSec = null;
function runningHead() {
  if (!rh) return 0;
  const on = titleBlock ? titleBlock.getBoundingClientRect().bottom < 0 : window.scrollY > 200;
  rh.classList.toggle('d04-on', on);
  const off = (on ? rh.offsetHeight : 0) + 12;
  let part = null;
  for (const p of parts) { if (p.getBoundingClientRect().top <= off) part = p; else break; }
  let sec = null;
  if (part) {
    const subs = part.querySelectorAll(':scope > section.c-level-2');
    for (const s of subs) { if (s.getBoundingClientRect().top <= off) sec = s; else break; }
  }
  const ph = part ? part.querySelector(':scope > .c-h') : null;
  const sh = sec ? sec.querySelector(':scope > .c-h') : null;
  if (ph !== lastPart) { fill(rhPart, ph); lastPart = ph; }
  if (sh !== lastSec) { fill(rhSec, sh); lastSec = sh; }
  return on ? rh.offsetHeight : 0;
}

/* long tables: the head row follows the reader down the table (the table sits in a sideways
   scroll box, so position: sticky cannot do it) */
const longTables = Array.prototype.slice.call(doc.querySelectorAll('table.c-table'))
  .filter(function (t) {
    return t.tHead && t.tBodies[0] && t.tBodies[0].rows.length > 12 && !t.closest('details');
  });
function stickHeads(top) {
  for (const t of longTables) {
    const r = t.getBoundingClientRect();
    const head = t.tHead;
    const rows = t.tBodies[0].rows;
    const room = r.height - head.offsetHeight - rows[rows.length - 1].offsetHeight;
    let y = Math.max(0, Math.min(Math.ceil(top - r.top), room));
    if (r.bottom < 0 || r.top > window.innerHeight) y = 0;
    head.style.transform = y > 0 ? 'translateY(' + y + 'px)' : '';
    head.classList.toggle('d04-stuck', y > 0);
  }
}

let queued = false;
function update() {
  queued = false;
  const top = runningHead();
  stickHeads(top);
}
function onScroll() {
  if (!queued) { queued = true; window.requestAnimationFrame(update); }
}
window.addEventListener('scroll', onScroll, { passive: true });
window.addEventListener('resize', onScroll);
update();

/* The fixed head never covers the top of a figure or table: while one starts inside the head's
   band (after a jump that ignores scroll-margin, or in a capture), the head steps aside. */
(function () {
  var head = document.querySelector('.d04-runhead');
  if (!head) return;
  var blocks = Array.prototype.slice.call(document.querySelectorAll('figure.c-figure, figure.c-tablefig'));
  var queued = false;
  function clear() {
    queued = false;
    var h = head.offsetHeight || 0, hit = false;
    for (var k = 0; k < blocks.length && !hit; k++) {
      var r = blocks[k].getBoundingClientRect();
      if (r.top > -4 && r.top < h + 2 && r.height > 0) hit = true;
    }
    head.classList.toggle('c-head-clear', hit);
  }
  function ask() { if (!queued) { queued = true; requestAnimationFrame(clear); } }
  window.addEventListener('scroll', ask, { passive: true });
  window.addEventListener('resize', ask);
  clear();
})();
