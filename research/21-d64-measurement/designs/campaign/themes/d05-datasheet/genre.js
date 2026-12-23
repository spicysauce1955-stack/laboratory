/* d05 datasheet: compact index, section tabs (sticky) with the current section, footer document
   line, and table heads kept in view. Every entry is cloned from the rendered document. */
var dsDoc = {};
try { dsDoc = JSON.parse(document.getElementById('lab-doc').textContent) || {}; } catch (e) { dsDoc = {}; }
var dsRoot = document.documentElement;
var dsPage = document.querySelector('.ds-page');

function dsEl(tag, cls, parent, text) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function dsInline(src, into) {
  var c = src.cloneNode(true);
  Array.prototype.forEach.call(c.querySelectorAll('a'), function (a) {
    while (a.firstChild) a.parentNode.insertBefore(a.firstChild, a);
    a.parentNode.removeChild(a);
  });
  Array.prototype.forEach.call(c.querySelectorAll('[id]'), function (n) { n.removeAttribute('id'); });
  while (c.firstChild) into.appendChild(c.firstChild);
  return into;
}
function dsNum(h) {
  var n = h.getAttribute('data-number') || '';
  return (n && h.tagName === 'H2' && h.closest('.c-appendix')) ? 'Appendix ' + n : n;
}

/* ---------------------------------------------------------------- document number, footer */
(function () {
  var md = dsDoc.metadata || {};
  var own = document.querySelector('.ds-docno[data-from="meta"]');
  if (own && own.textContent.trim()) dsRoot.style.setProperty('--ds-no', JSON.stringify(own.textContent.trim()));
  var t = document.querySelector('.ds-foot-title'), d = document.querySelector('.ds-foot-date');
  var ti = document.querySelector('.c-doc-title');
  if (t && ti) t.textContent = ti.textContent;
  if (d && md.date) d.textContent = String(md.date);
  var rev = md.revision || md.version || md.rev;
  var r = document.querySelector('.ds-foot-rev');
  if (r && rev) r.textContent = 'Rev. ' + rev;
})();

/* ---------------------------------------------------------------- compact index */
(function () {
  var box = document.getElementById('ds-index');
  if (!box || !dsPage) return;
  var heads = Array.prototype.slice.call(dsPage.querySelectorAll('h1.c-h, h2.c-h'));
  var h = dsEl('h2', 'ds-index-h', box, 'Contents'); h.id = 'ds-index-h';
  box.setAttribute('role', 'navigation'); box.setAttribute('aria-labelledby', 'ds-index-h');
  var ol = dsEl('ol', null, box);
  heads.forEach(function (hd) {
    var lv = hd.tagName === 'H1' ? 1 : 2;
    var li = dsEl('li', 'l' + lv, ol);
    if (lv === 2 && hd.closest('.c-appendix')) li.classList.add('ds-app');
    var a = dsEl('a', null, li); a.href = '#' + hd.id;
    dsEl('span', 'ds-n', a, dsNum(hd));
    var t = hd.querySelector('.c-title');
    dsInline(t || hd, dsEl('span', 'ds-t', a));
  });
})();

/* ---------------------------------------------------------------- section tabs */
(function () {
  var bar = document.querySelector('.ds-tabs'), list = document.querySelector('.ds-tabs-list'),
    cur = document.querySelector('.ds-tabs-cur');
  if (!bar || !list || !dsPage) return;
  /* one tab per numbered part (1, 2, ...) and one for the appendices (A–E) */
  var parts = Array.prototype.slice.call(dsPage.querySelectorAll('section.c-level-1')).filter(function (s) {
    return s.getAttribute('data-number') || s.classList.contains('c-appendix');
  });
  var tabs = parts.map(function (s) {
    var h = s.querySelector(':scope > .c-h');
    var label = s.getAttribute('data-number');
    if (!label) {
      var apps = s.querySelectorAll(':scope > section.c-appendix');
      label = apps.length ? apps[0].getAttribute('data-number') +
        (apps.length > 1 ? '–' + apps[apps.length - 1].getAttribute('data-number') : '') : '';
    }
    var a = dsEl('a', null, list, label); a.href = '#' + (h ? h.id : '');
    if (h) a.title = (s.getAttribute('data-number') ? s.getAttribute('data-number') + ' ' : '') + h.textContent.trim();
    return { sec: s, a: a };
  });
  var marks = Array.prototype.slice.call(dsPage.querySelectorAll('h1.c-h, h2.c-h, .ds-index-h'));
  var lastTab = null, lastMark = null, queued = false;
  function setH() { dsRoot.style.setProperty('--tabs-h', bar.offsetHeight + 'px'); }
  function update() {
    queued = false;
    var lim = bar.offsetHeight + 80, lo = 0, hi = marks.length - 1, found = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (marks[mid].getBoundingClientRect().top <= lim) { found = mid; lo = mid + 1; } else hi = mid - 1;
    }
    var m = found >= 0 ? marks[found] : null;
    if (m !== lastMark && cur) {
      lastMark = m; cur.textContent = '';
      if (m) {
        var n = m.classList.contains('c-h') ? dsNum(m) : '';
        if (n) dsEl('span', 'ds-cur-no', cur, n);
        var t = m.querySelector('.c-title');
        if (t) dsInline(t, cur); else cur.appendChild(document.createTextNode(m.textContent));
      }
    }
    var tab = null;
    tabs.forEach(function (t) { if (t.sec.getBoundingClientRect().top <= lim) tab = t; });
    if (tab && tab.sec.getBoundingClientRect().bottom < lim) tab = null;
    if (tab !== lastTab) {
      if (lastTab) lastTab.a.removeAttribute('aria-current');
      if (tab) {
        tab.a.setAttribute('aria-current', 'true');
        var l = list, x = tab.a.offsetLeft - l.offsetLeft;
        if (l.scrollWidth > l.clientWidth && (x < l.scrollLeft || x + tab.a.offsetWidth > l.scrollLeft + l.clientWidth))
          l.scrollLeft = x - 20;
      }
      lastTab = tab;
    }
  }
  function queue() { if (!queued) { queued = true; requestAnimationFrame(update); } }
  setH(); update();
  window.addEventListener('scroll', queue, { passive: true });
  window.addEventListener('resize', function () { setH(); queue(); });
  window.addEventListener('hashchange', queue);
})();

/* ---------------------------------------------------------------- table heads in view */
(function () {
  if (!dsPage) return;
  var figs = Array.prototype.slice.call(dsPage.querySelectorAll('figure.c-tablefig'));
  function layout() {
    figs.forEach(function (f) {
      var sc = f.querySelector(':scope > .c-scroll'), t = sc && sc.querySelector('table');
      if (!t) return;
      sc.classList.remove('ds-fit', 'ds-box');
      f.classList.remove('ds-auto');
      var col = f.clientWidth;
      t.style.width = 'max-content'; var maxW = t.offsetWidth; t.style.width = '';
      if (maxW < col * 0.5 && t.rows.length && t.rows[0].cells.length <= 6) f.classList.add('ds-auto');
      if (sc.scrollWidth <= sc.clientWidth + 1) sc.classList.add('ds-fit');
      else if (t.offsetHeight > window.innerHeight * 0.9) sc.classList.add('ds-box');
    });
  }
  var tmr = null;
  layout();
  window.addEventListener('resize', function () { clearTimeout(tmr); tmr = setTimeout(layout, 120); });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(layout);
})();

/* The fixed head never covers the top of a figure or table: while one starts inside the head's
   band (after a jump that ignores scroll-margin, or in a capture), the head steps aside. */
(function () {
  var head = document.querySelector('.ds-tabs');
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
