/* d02-tufte genre script (the build wraps it in { }).
   1. Small figures go to the margin (a margin figure, as in the handout): few points, few
      rows, short labels. The CSS only honours this on wide screens.
   2. Tables wider than the main column take the full width, caption above; long tables keep
      their head in view.
   3. A centred x-axis title never runs past the edge of a narrow figure. */
var MAIN_PX = function () { return parseFloat(getComputedStyle(document.documentElement).fontSize) * 32; };

function seriesCount(spec, rows) {
  var r = spec.roles || {};
  if (Array.isArray(r.y)) return r.y.length;
  if (typeof r.series === 'string') {
    var seen = {};
    rows.forEach(function (row) { seen[String(row[r.series])] = 1; });
    return Object.keys(seen).length;
  }
  return 1;
}
function maxLabel(spec, rows) {
  var col = (spec.roles || {}).label, m = 0;
  if (typeof col !== 'string') return 0;
  rows.forEach(function (row) { m = Math.max(m, String(row[col] === null || row[col] === undefined ? '' : row[col]).length); });
  return m;
}
function isSmall(id) {
  var L = window.LabCharts, spec = L.spec(id);
  if (!spec) return false;
  var rows = L.rows(id) || [], r = spec.roles || {}, n = rows.length, s = seriesCount(spec, rows);
  if (r.facet || r.aux || r.group && spec.type !== 'interval_dots') return false;
  if (spec.type === 'lines' || spec.type === 'scatter') return n <= 12 && s <= 1;
  if (spec.type === 'interval_dots') return n <= 6 && maxLabel(spec, rows) <= 18;
  if (spec.type === 'bars') return n <= 5 && s <= 1 && !r.stack && maxLabel(spec, rows) <= 14;
  return false;
}
if (window.LabCharts) {
  Array.prototype.forEach.call(document.querySelectorAll('figure.c-figure.t-main[data-figure]'), function (f) {
    try { if (isSmall(f.getAttribute('data-figure'))) { f.classList.remove('t-main'); f.classList.add('t-margin'); } } catch (e) { /* layout hint only */ }
  });
}

/* keep a centred x-axis title inside the figure */
function clampTitles(fig) {
  var s = fig && fig.querySelector('svg.c-svg');
  if (!s) return;
  var W = s.viewBox && s.viewBox.baseVal ? s.viewBox.baseVal.width : s.clientWidth;
  Array.prototype.forEach.call(s.querySelectorAll('g.c-axis-x text.c-axis-title'), function (t) {
    var bb = t.getBBox(), x = +t.getAttribute('x');
    if (bb.width > W - 4) return;
    if (bb.x + bb.width > W - 2) t.setAttribute('x', (x - (bb.x + bb.width - W + 2)).toFixed(1));
    else if (bb.x < 2) t.setAttribute('x', (x + 2 - bb.x).toFixed(1));
  });
}
if (window.LabCharts) {
  window.LabCharts.on('render', function (d) {
    if (!d || !d.ok) return;
    try { clampTitles(document.querySelector('.c-figure[data-figure="' + String(d.id).replace(/["\\]/g, '\\$&') + '"]')); } catch (e) { /* cosmetic */ }
  });
}
Array.prototype.forEach.call(document.querySelectorAll('.c-figure[data-figure]'), function (f) {
  try { clampTitles(f); } catch (e) { /* cosmetic */ }
});

/* tables */
function fitTables() {
  var main = MAIN_PX();
  Array.prototype.forEach.call(document.querySelectorAll('figure.c-tablefig'), function (fig) {
    var sc = fig.querySelector(':scope > .c-scroll'), t = sc && sc.querySelector('table');
    if (!t) return;
    var old = t.style.width;
    t.style.width = 'max-content';
    var natural = t.offsetWidth;
    t.style.width = old;
    fig.classList.toggle('t-wide', natural > main + 8);
    /* a long table is one taller than the screen */
    sc.classList.remove('j-long', 'j-fits');
    var long = t.offsetHeight > window.innerHeight * 0.8;
    sc.classList.toggle('j-long', long);
    if (long) sc.classList.toggle('j-fits', t.offsetWidth <= fig.clientWidth + 1);
  });
}
var fitTimer = 0;
window.addEventListener('resize', function () { clearTimeout(fitTimer); fitTimer = setTimeout(fitTables, 120); });
if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitTables, function () {});
fitTables();
