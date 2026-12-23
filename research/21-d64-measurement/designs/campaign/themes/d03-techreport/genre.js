/* d03 techreport: contents page, lists of figures and tables, nomenclature pointer, running
   header (report number + current section), wide tables widened to the page and table heads kept
   in view. Every entry is cloned from the rendered document; nothing is typed here. */
var trDoc = {};
try { trDoc = JSON.parse(document.getElementById('lab-doc').textContent) || {}; } catch (e) { trDoc = {}; }
var trRoot = document.documentElement;
var trPage = document.querySelector('.tr-page');

function trEl(tag, cls, parent, text) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
/* Inline copy of a node's content: links unwrapped, ids dropped, so it can sit inside a link. */
function trInline(src, into) {
  var c = src.cloneNode(true);
  Array.prototype.forEach.call(c.querySelectorAll('a'), function (a) {
    while (a.firstChild) a.parentNode.insertBefore(a.firstChild, a);
    a.parentNode.removeChild(a);
  });
  Array.prototype.forEach.call(c.querySelectorAll('[id]'), function (n) { n.removeAttribute('id'); });
  while (c.firstChild) into.appendChild(c.firstChild);
  return into;
}
/* The first sentence of a caption (a list entry shows the caption's short form). */
function trFirstSentence(src, into) {
  var c = src.cloneNode(true);
  var walker = document.createTreeWalker(c, NodeFilter.SHOW_TEXT, null);
  var nodes = [], n;
  while ((n = walker.nextNode())) nodes.push(n);
  for (var i = 0; i < nodes.length; i++) {
    var t = nodes[i];
    if (t.parentElement && t.parentElement.closest('.c-math, .katex, sup, sub')) continue;
    var re = /\.(?=\s|$)/g, m;
    while ((m = re.exec(t.data))) {
      var rest = t.data.slice(m.index + 1);
      for (var j = i + 1; j < nodes.length && rest.length < 4; j++) rest += nodes[j].data;
      if (/^\s+["“(A-Z]/.test(rest)) {
        var r = document.createRange();
        r.setStart(t, m.index + 1);
        r.setEndAfter(c.lastChild);
        r.deleteContents();
        return trInline(c, into);
      }
    }
  }
  return trInline(c, into);
}
function trLabelNum(h) {
  var num = h.getAttribute('data-number') || '';
  if (num && h.tagName === 'H2' && h.closest('.c-appendix')) return 'Appendix ' + num;
  return num;
}

/* ---------------------------------------------------------------- report number, end line */
(function () {
  var rep = document.querySelector('.tr-dc tr.tr-dc-report[data-key] td');
  if (rep && rep.textContent.trim()) trRoot.style.setProperty('--tr-repno', JSON.stringify(rep.textContent.trim()));
  var md = trDoc.metadata || {};
  var ed = document.querySelector('.tr-eod-date');
  if (ed && md.date) ed.textContent = String(md.date);
})();

/* ---------------------------------------------------------------- contents and lists */
(function () {
  var front = document.getElementById('tr-front');
  if (!front || !trPage) return;
  var heads = Array.prototype.slice.call(trPage.querySelectorAll('h1.c-h, h2.c-h, h3.c-h'));

  var nav = trEl('nav', 'tr-contents', front);
  nav.setAttribute('aria-labelledby', 'tr-contents-h');
  var h = trEl('h2', 'tr-fh', nav, 'Contents'); h.id = 'tr-contents-h';
  var ol = trEl('ol', 'tr-toc', nav);
  heads.forEach(function (hd) {
    var lv = +(hd.getAttribute('data-level') || hd.tagName.slice(1));
    var li = trEl('li', 't' + lv, ol);
    if (lv === 2 && hd.closest('.c-appendix')) li.classList.add('tr-app');
    var a = trEl('a', null, li); a.href = '#' + hd.id;
    var num = trLabelNum(hd);
    trEl('span', 'tr-n', a, num);
    var t = hd.querySelector('.c-title');
    trInline(t || hd, trEl('span', 'tr-t', a));
  });

  var figs = Array.prototype.slice.call(trPage.querySelectorAll('figure.c-figure[data-figure]'));
  if (figs.length) {
    var nf = trEl('nav', 'tr-lof', front); nf.setAttribute('aria-labelledby', 'tr-lof-h');
    var hf = trEl('h2', 'tr-fh', nf, 'List of figures'); hf.id = 'tr-lof-h';
    var olf = trEl('ol', 'tr-lists', nf);
    figs.forEach(function (f) {
      var a = trEl('a', null, trEl('li', null, olf)); a.href = '#' + f.id;
      trEl('span', 'tr-n', a, f.getAttribute('data-label') || '');
      var t = f.querySelector('.c-fig-title-text');
      if (t) trInline(t, trEl('span', 'tr-t', a));
    });
  }
  var tabs = Array.prototype.slice.call(trPage.querySelectorAll('figure.c-tablefig[data-table]'));
  if (tabs.length) {
    var nt = trEl('nav', 'tr-lot', front); nt.setAttribute('aria-labelledby', 'tr-lot-h');
    var ht = trEl('h2', 'tr-fh', nt, 'List of tables'); ht.id = 'tr-lot-h';
    var olt = trEl('ol', 'tr-lists', nt);
    tabs.forEach(function (f) {
      var a = trEl('a', null, trEl('li', null, olt)); a.href = '#' + f.id;
      trEl('span', 'tr-n', a, f.getAttribute('data-label') || '');
      var t = f.querySelector('.c-tab-text');
      if (t) trFirstSentence(t, trEl('span', 'tr-t', a));
    });
  }
  var sym = heads.filter(function (hd) {
    var t = hd.querySelector('.c-title');
    return hd.closest('.c-appendix') && hd.tagName === 'H2' && t &&
      /symbol|nomenclature|notation|glossary/i.test(t.textContent);
  })[0];
  if (sym) {
    var ns = trEl('nav', 'tr-nom', front); ns.setAttribute('aria-labelledby', 'tr-nom-h');
    var hn = trEl('h2', 'tr-fh', ns, 'Nomenclature'); hn.id = 'tr-nom-h';
    var li = trEl('li', 'tr-app', trEl('ol', 'tr-toc', ns));
    var a = trEl('a', null, li); a.href = '#' + sym.id;
    trEl('span', 'tr-n', a, trLabelNum(sym));
    trInline(sym.querySelector('.c-title'), trEl('span', 'tr-t', a));
  }
})();

/* ---------------------------------------------------------------- running header */
(function () {
  var rh = document.querySelector('.tr-rh');
  var out = document.querySelector('.tr-rh-sec');
  if (!rh || !out || !trPage) return;
  var marks = Array.prototype.slice.call(trPage.querySelectorAll(
    '.tr-fh, h1.c-h, h2.c-h'));
  var current = null, queued = false;
  function setH() { trRoot.style.setProperty('--rh-h', rh.offsetHeight + 'px'); }
  function show(hd) {
    if (hd === current) return;
    current = hd;
    out.textContent = '';
    if (!hd) return;
    var num = hd.classList.contains('tr-fh') ? '' : trLabelNum(hd);
    if (num) trEl('span', 'tr-rh-num', out, num);
    var t = hd.querySelector('.c-title');
    if (t) trInline(t, out); else out.appendChild(document.createTextNode(hd.textContent));
  }
  function update() {
    queued = false;
    var lim = rh.offsetHeight + 80, lo = 0, hi = marks.length - 1, found = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (marks[mid].getBoundingClientRect().top <= lim) { found = mid; lo = mid + 1; } else hi = mid - 1;
    }
    show(found >= 0 ? marks[found] : null);
  }
  function queue() { if (!queued) { queued = true; requestAnimationFrame(update); } }
  setH(); update();
  window.addEventListener('scroll', queue, { passive: true });
  window.addEventListener('resize', function () { setH(); queue(); });
  window.addEventListener('hashchange', queue);
})();

/* ---------------------------------------------------------------- wide tables, table heads */
(function () {
  if (!trPage) return;
  var figs = Array.prototype.slice.call(trPage.querySelectorAll('figure.c-tablefig'));
  function measure(t, w) { t.style.width = w; var v = t.offsetWidth; t.style.width = ''; return v; }
  function layout() {
    var vw = document.documentElement.clientWidth;
    var avail = Math.min(vw - 64, 1180);
    figs.forEach(function (f) {
      var sc = f.querySelector(':scope > .c-scroll'), t = sc && sc.querySelector('table');
      if (!t) return;
      f.classList.remove('tr-wide');
      f.style.removeProperty('--tr-wide-w'); f.style.removeProperty('--tr-wide-ml');
      sc.classList.remove('tr-fit', 'tr-box');
      f.classList.remove('tr-auto');
      var col = f.parentElement.clientWidth;
      var minW = measure(t, 'min-content'), maxW = measure(t, 'max-content');
      if (avail > col + 40 && minW > col + 1) {
        var w = Math.max(col, Math.min(avail, Math.max(minW, Math.min(maxW, avail))));
        f.style.setProperty('--tr-wide-w', w + 'px');
        f.style.setProperty('--tr-wide-ml', Math.round((col - w) / 2) + 'px');
        f.classList.add('tr-wide');
      }
      else if (maxW < col * 0.62 && t.rows.length && t.rows[0].cells.length <= 6) f.classList.add('tr-auto');
      if (sc.scrollWidth <= sc.clientWidth + 1) sc.classList.add('tr-fit');
      /* a long table that also scrolls sideways gets a page-high box, so its head and its
         horizontal scrollbar stay in view */
      else if (t.offsetHeight > window.innerHeight * 0.9) sc.classList.add('tr-box');
    });
  }
  var tmr = null;
  function later() { clearTimeout(tmr); tmr = setTimeout(layout, 120); }
  layout();
  window.addEventListener('resize', later);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(layout);
})();

/* The fixed head never covers the top of a figure or table: while one starts inside the head's
   band (after a jump that ignores scroll-margin, or in a capture), the head steps aside. */
(function () {
  var head = document.querySelector('.tr-rh');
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
