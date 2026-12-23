/* d01-journal genre script (the build wraps it in { }).
   1. Figures: the journal frame carries ticks on all four sides; mirror the major ticks onto
      the top and right edges and add minor ticks on linear axes (from the drawn tick labels).
   2. A running head: the short title and the current section, as on a printed page.
   3. Long tables keep their head in view: sticky to the page when the table fits its box,
      inside its own scroll box when it does not. */
var NS = 'http://www.w3.org/2000/svg';
var MINOR = 2.6;

function num(el) {
  if (!el || el.querySelector('tspan.c-sup')) return null;
  var s = (el.textContent || '').replace(/[\u2212\u2012\u2013]/g, '-').replace(/[,\u202f\u2009\s]/g, '').replace(/^\$/, '').replace(/%$/, '');
  return /^-?\d*\.?\d+$/.test(s) ? parseFloat(s) : null;
}
function mk(parent, x1, y1, x2, y2) {
  var l = document.createElementNS(NS, 'line');
  l.setAttribute('x1', x1.toFixed(2)); l.setAttribute('y1', y1.toFixed(2));
  l.setAttribute('x2', x2.toFixed(2)); l.setAttribute('y2', y2.toFixed(2));
  l.setAttribute('class', 'j-tick');
  parent.appendChild(l);
}
/* Minor tick positions (pixels) for one axis, or [] when the axis is not plainly linear.
   pos: major tick positions; vals: their label values (null where unreadable). */
function minors(pos, vals, lo, hi) {
  if (pos.length < 2) return [];
  var pairs = [];
  for (var i = 0; i < pos.length; i++) if (vals[i] !== null) pairs.push([pos[i], vals[i]]);
  if (pairs.length < 2) return [];
  var k = (pairs[1][1] - pairs[0][1]) / (pairs[1][0] - pairs[0][0]);
  if (!isFinite(k) || k === 0) return [];
  for (var j = 2; j < pairs.length; j++) {
    var pred = pairs[0][1] + (pairs[j][0] - pairs[0][0]) * k;
    if (Math.abs(pred - pairs[j][1]) > 1e-6 * Math.max(1, Math.abs(pairs[j][1]))) return [];
  }
  var sp = pos[1] - pos[0];
  for (var m = 2; m < pos.length; m++) if (Math.abs(pos[m] - pos[m - 1] - sp) > 1) return [];
  var step = Math.abs(sp * k);
  var mant = step / Math.pow(10, Math.floor(Math.log10(step) + 1e-9));
  var n = Math.abs(mant - 2) < 1e-6 ? 4 : 5;
  var d = sp / n, out = [];
  var a = Math.min(lo, hi), b = Math.max(lo, hi);
  for (var p = pos[0] - d; p >= a - 0.5 && p <= b + 0.5; p -= d) out.push(p);
  for (var q = pos[0] + d, c = 1; q >= a - 0.5 && q <= b + 0.5; q += d, c++) if (c % n) out.push(q);
  return out;
}
function nearestLabel(labels, v, key) {
  var best = null, bd = 7;
  labels.forEach(function (l) { var dd = Math.abs(l[key] - v); if (dd < bd) { bd = dd; best = l.el; } });
  return best;
}
function decorate(fig) {
  var s = fig && fig.querySelector('svg.c-svg');
  if (!s || s.getAttribute('data-j-ticks')) return;
  s.setAttribute('data-j-ticks', '1');
  var frames = Array.prototype.map.call(s.querySelectorAll('rect.c-frame'), function (r) {
    return { x: +r.getAttribute('x'), y: +r.getAttribute('y'), w: +r.getAttribute('width'), h: +r.getAttribute('height') };
  });
  /* keep a centred x-axis title inside the figure on narrow screens */
  var W = s.viewBox && s.viewBox.baseVal ? s.viewBox.baseVal.width : s.clientWidth;
  Array.prototype.forEach.call(s.querySelectorAll('g.c-axis-x text.c-axis-title'), function (t) {
    var bb = t.getBBox(), x = +t.getAttribute('x');
    if (bb.width > W - 4) return;
    if (bb.x + bb.width > W - 2) t.setAttribute('x', (x - (bb.x + bb.width - W + 2)).toFixed(1));
    else if (bb.x < 2) t.setAttribute('x', (x + 2 - bb.x).toFixed(1));
  });
  if (!frames.length) return;
  Array.prototype.forEach.call(s.querySelectorAll('g.c-axis-x'), function (ax) {
    var t = Array.prototype.map.call(ax.querySelectorAll('line.c-tick'), function (l) {
      return { p: +l.getAttribute('x1'), y1: +l.getAttribute('y1'), y2: +l.getAttribute('y2') };
    });
    if (!t.length) return;
    var fr = frames.filter(function (f) {
      return Math.abs(f.y + f.h - t[0].y1) < 1.5 && t.every(function (k) { return k.p >= f.x - 1 && k.p <= f.x + f.w + 1; });
    })[0];
    if (!fr) return;
    var L = Math.abs(t[0].y2 - t[0].y1) || 5;
    var g = document.createElementNS(NS, 'g'); g.setAttribute('class', 'j-ticks'); g.setAttribute('aria-hidden', 'true');
    ax.appendChild(g);
    t.forEach(function (k) { mk(g, k.p, fr.y, k.p, fr.y + L); });
    var labels = Array.prototype.map.call(ax.querySelectorAll('text.c-tick-label'), function (el) { return { el: el, x: +el.getAttribute('x') }; });
    var pos = t.map(function (k) { return k.p; });
    var vals = pos.map(function (p) { return num(nearestLabel(labels, p, 'x')); });
    minors(pos, vals, fr.x, fr.x + fr.w).forEach(function (p) {
      mk(g, p, fr.y + fr.h, p, fr.y + fr.h - MINOR); mk(g, p, fr.y, p, fr.y + MINOR);
    });
  });
  Array.prototype.forEach.call(s.querySelectorAll('g.c-axis-y'), function (ax) {
    var t = Array.prototype.map.call(ax.querySelectorAll('line.c-tick'), function (l) {
      return { p: +l.getAttribute('y1'), x1: +l.getAttribute('x1'), x2: +l.getAttribute('x2') };
    });
    if (!t.length) return;
    var fr = frames.filter(function (f) {
      return Math.abs(f.x - t[0].x1) < 1.5 && t.every(function (k) { return k.p >= f.y - 1 && k.p <= f.y + f.h + 1; });
    })[0];
    if (!fr) return;
    var L = Math.abs(t[0].x2 - t[0].x1) || 5, R = fr.x + fr.w;
    var g = document.createElementNS(NS, 'g'); g.setAttribute('class', 'j-ticks'); g.setAttribute('aria-hidden', 'true');
    ax.appendChild(g);
    t.forEach(function (k) { mk(g, R, k.p, R - L, k.p); });
    var labels = Array.prototype.map.call(ax.querySelectorAll('text.c-tick-label'), function (el) {
      return { el: el, y: +el.getAttribute('y') - 0.35 * 13 };
    });
    var pos = t.map(function (k) { return k.p; });
    var vals = pos.map(function (p) { return num(nearestLabel(labels, p, 'y')); });
    minors(pos, vals, fr.y, fr.y + fr.h).forEach(function (p) {
      mk(g, fr.x, p, fr.x + MINOR, p); mk(g, R, p, R - MINOR, p);
    });
  });
}
function decorateAll() {
  Array.prototype.forEach.call(document.querySelectorAll('.c-figure[data-figure]'), function (f) {
    try { decorate(f); } catch (e) { /* decoration only */ }
  });
}
if (window.LabCharts) {
  window.LabCharts.on('render', function (d) {
    if (!d || !d.ok) return;
    var f = document.querySelector('.c-figure[data-figure="' + String(d.id).replace(/["\\]/g, '\\$&') + '"]');
    try { decorate(f); } catch (e) { /* decoration only */ }
  });
}
decorateAll();

/* ---------------------------------------------------------------- running head */
var root = document.documentElement;
var contents = document.getElementById('contents');
var heads = Array.prototype.slice.call(document.querySelectorAll('.j-matter :is(h1, h2).c-h'));
var titleEl = document.querySelector('.c-doc-title');
var rh = document.createElement('div');
rh.className = 'j-rh';
rh.setAttribute('aria-hidden', 'true');
var rin = document.createElement('div'); rin.className = 'j-rh-in'; rh.appendChild(rin);
var rt = document.createElement('a'); rt.className = 'j-rh-title'; rt.href = '#contents'; rt.tabIndex = -1;
rt.textContent = titleEl ? titleEl.textContent.trim() : document.title;
rin.appendChild(rt);
var rs = document.createElement('a'); rs.className = 'j-rh-sec'; rs.tabIndex = -1; rin.appendChild(rs);
document.body.insertBefore(rh, document.body.firstChild);
function label(hd) {
  var n = hd.querySelector('.c-secnum'), t = hd.querySelector('.c-title');
  var num = n ? n.textContent.trim() : '';
  if (num && hd.closest('.c-appendix') && hd.tagName === 'H2') num = 'Appendix ' + num + ':';
  return [num, t ? t.textContent.trim() : hd.textContent.trim()];
}
var cur = null, on = false, ticking = false;
var blocks = Array.prototype.slice.call(document.querySelectorAll('figure.c-figure, figure.c-tablefig'));
root.style.setProperty('--rh-h', rh.offsetHeight + 'px');
function update() {
  ticking = false;
  var show = contents ? contents.getBoundingClientRect().bottom < 0 : window.scrollY > 600;
  // never over the top of a figure or table: step aside while one starts under the head
  if (show) {
    var band = rh.offsetHeight + 4;
    for (var k = 0; k < blocks.length; k++) {
      var bt = blocks[k].getBoundingClientRect().top;
      if (bt > -4 && bt < band) { show = false; break; }
    }
  }
  if (show !== on) {
    on = show;
    rh.classList.toggle('j-on', on);
    root.style.setProperty('--rh', on ? rh.offsetHeight + 'px' : '0px');
  }
  if (!on) return;
  var lim = rh.offsetHeight + 12, best = null;
  for (var i = 0; i < heads.length; i++) {
    if (heads[i].getBoundingClientRect().top <= lim) best = heads[i]; else break;
  }
  if (best !== cur) {
    cur = best;
    rs.textContent = '';
    if (best) {
      var l = label(best);
      if (l[0]) { var sn = document.createElement('span'); sn.className = 'j-rh-num'; sn.textContent = l[0]; rs.appendChild(sn); }
      rs.appendChild(document.createTextNode(l[1]));
      rs.href = '#' + best.id;
    } else rs.removeAttribute('href');
  }
}
function onScroll() { if (!ticking) { ticking = true; requestAnimationFrame(update); } }
window.addEventListener('scroll', onScroll, { passive: true });
window.addEventListener('resize', onScroll);
update();

/* ---------------------------------------------------------------- long tables */
function fitTables() {
  Array.prototype.forEach.call(document.querySelectorAll('.c-tablefig > .c-scroll'), function (sc) {
    var t = sc.querySelector('table');
    if (!t) return;
    /* a long table is one taller than the screen */
    sc.classList.remove('j-long', 'j-fits');
    var long = t.offsetHeight > window.innerHeight * 0.8;
    sc.classList.toggle('j-long', long);
    if (!long) return;
    var box = sc.parentNode.clientWidth;
    sc.classList.toggle('j-fits', t.offsetWidth <= box + 1);
  });
}
/* display equations wider than the column take the margins, when the page has them */
function fitEquations() {
  Array.prototype.forEach.call(document.querySelectorAll('.c-eq'), function (eq) {
    var b = eq.querySelector('.c-eq-body');
    if (!b) return;
    eq.classList.remove('j-wide');
    if (b.scrollWidth > b.clientWidth + 1) eq.classList.add('j-wide');
  });
}
function fitAll() { fitTables(); fitEquations(); }
var fitTimer = 0;
window.addEventListener('resize', function () { clearTimeout(fitTimer); fitTimer = setTimeout(fitAll, 120); });
if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitAll, function () {});
fitAll();
