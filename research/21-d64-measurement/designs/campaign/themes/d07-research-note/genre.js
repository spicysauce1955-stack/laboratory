// d07 research note: the running header (document title, current part and section, date) and
// the footer date. Text is copied from the page's own headings and front matter.
var root = document.documentElement;
var run = document.querySelector('.rn-running');
var mast = document.querySelector('.c-titleblock');
var secEl = document.querySelector('.rn-run-sec');
var heads = Array.prototype.slice.call(document.querySelectorAll('h1.c-h, h2.c-h'));
var meta = {};
try { meta = JSON.parse(document.getElementById('lab-doc').textContent).metadata || {}; } catch (e) { meta = {}; }
document.querySelectorAll('.rn-run-date, .rn-foot-date').forEach(function (el) { el.textContent = meta.date || ''; });
function label(h) {
  var n = h.querySelector('.c-secnum'), t = h.querySelector('.c-title');
  return ((n ? n.textContent + ' ' : '') + (t ? t.textContent : h.textContent)).trim();
}
var ticking = false;
function update() {
  ticking = false;
  var past = mast ? mast.getBoundingClientRect().bottom < 0 : window.scrollY > 200;
  root.classList.toggle('rn-scrolled', past);
  if (!past || !secEl) return;
  var part = null, sec = null;
  for (var i = 0; i < heads.length; i++) {
    if (heads[i].getBoundingClientRect().top > 70) break;
    if (heads[i].tagName === 'H1') { part = heads[i]; sec = null; } else sec = heads[i];
    if (sec && sec.closest('.rn-disclosures')) part = null;
  }
  var txt = part ? label(part) : '';
  if (sec) txt += (txt ? ' · ' : '') + label(sec);
  if (secEl.textContent !== txt) secEl.textContent = txt;
}
window.addEventListener('scroll', function () {
  if (!ticking) { ticking = true; window.requestAnimationFrame(update); }
}, { passive: true });
update();

/* The fixed head never covers the top of a figure or table: while one starts inside the head's
   band (after a jump that ignores scroll-margin, or in a capture), the head steps aside. */
(function () {
  var head = document.querySelector('.rn-running');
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
