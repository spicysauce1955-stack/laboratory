/* charts.js: the one chart library of the campaign report (all ten themes).
 *
 * Implements exactly the eight SPEC figure types: timeseries_band, interval_dots, bars, lines,
 * scatter, strip, timeline, histogram; the axis scales linear, log2, pow2, log10 (and time for
 * timelines). Inline SVG sized to its container. Styled only through CSS classes and custom
 * properties (build/charts.css) plus a theme options object (see DEFAULTS and themes/README.md).
 *
 * Data: the JSON script element #lab-data, {"datasets": {...}, "figures": {...}}.
 * Markup: every <div class="c-chart" data-figure="ID"> inside <figure class="c-figure">.
 * API: window.LabCharts (init, renderAll, render, setCursor, clearCursor, on, spec, rows, ready).
 */
(function () {
  'use strict';

  var SVGNS = 'http://www.w3.org/2000/svg';
  var DEFAULTS = {
    ticks: 'out',            // 'out' | 'in' | 'none'
    tickLength: 5,
    frame: 'axes',           // 'axes' | 'range' | 'box' | 'none'
    grid: 'value',           // 'none' | 'value' | 'both'   (aliases: 'y' = value, 'xy' = both)
    labels: 'direct',        // 'direct' (line ends, when <= maxDirect series and no collision) | 'legend'
    maxDirect: 4,
    legend: 'top',           // 'top' | 'bottom'
    table: 'details',        // 'details' | 'open' | 'none'
    tableSummary: 'Data table',
    tooltip: true,
    crosshair: true,
    linkCursor: false,       // hovering a time series moves the cursor on its linked figures
    xTitle: 'center',        // 'center' | 'end'
    yTitle: 'top',           // 'top' (horizontal, above the axis) | 'side' (rotated)
    numberFormat: { thousands: ',', decimal: '.', minus: '\u2212' },
    observedStep: true,
    pointRadius: 3.5,
    barThickness: 18,        // capped at 24
    barRadius: 4,            // rounded data end of bars (px); 0 = square ends
    rowHeight: 22,
    aspect: 0.56,
    minPlotHeight: 170,
    maxPlotHeight: 330,
    fontSize: 13,
    maxDotsMarkers: 30,      // series longer than this draw no point markers
    caps: 3,                 // half-length (px) of whisker caps on lines, scatter, interval_dots; 0 = none
    shapes: true,            // marker shape per palette slot (secondary encoding)
    dashes: true,            // dash pattern per palette slot on lines drawn without markers
    colorMap: {},            // series display name -> palette slot 1..8; merged over PROVIDER_SLOTS (applies to every figure)
    // automatic second line of a log axis title (spec axis "note" overrides; false = none)
    scaleNotes: { log2: 'log scale, base 2', pow2: 'log scale, base 2', log10: 'log scale, base 10' },
    calloutWidth: 210,       // max width (px) of a callout's text block before it wraps
    highlightLabel: 'Highlighted',          // legend text for highlighted rows (spec highlight.label overrides)
    mutedLabel: 'Others (muted)',           // legend text for the rest (spec highlight.others overrides)
    tableHighlightNote: 'Rows in bold are the ones highlighted in the chart.',
    tableCollapseNote: 'The chart summarises {groups}; this table lists every row.'
  };

  var opts = clone(DEFAULTS);
  var DATA = { datasets: {}, figures: {} };
  var state = {};            // figure id -> {width, ctx, tableDone}
  var cursorGroups = {};     // link group -> [{id, set(x), clear()}]
  var listeners = [];
  var readyResolve;
  var ready = new Promise(function (r) { readyResolve = r; });

  // ------------------------------------------------------------------ small utilities
  function clone(o) { return JSON.parse(JSON.stringify(o)); }
  function merge(a, b) {
    var out = clone(a);
    Object.keys(b || {}).forEach(function (k) {
      if (b[k] && typeof b[k] === 'object' && !Array.isArray(b[k]) && out[k] && typeof out[k] === 'object') {
        out[k] = merge(out[k], b[k]);
      } else { out[k] = b[k]; }
    });
    return out;
  }
  function svg(tag, attrs, parent) {
    var e = document.createElementNS(SVGNS, tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (attrs[k] !== null && attrs[k] !== undefined) e.setAttribute(k, attrs[k]);
    });
    if (parent) parent.appendChild(e);
    return e;
  }
  function h(tag, cls, parent, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function uniq(arr) { var s = []; arr.forEach(function (v) { if (s.indexOf(v) < 0) s.push(v); }); return s; }
  function extent(vals) {
    var lo = Infinity, hi = -Infinity;
    vals.forEach(function (v) { if (isNum(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } });
    return lo <= hi ? [lo, hi] : null;
  }
  function median(a) {
    var s = a.filter(isNum).slice().sort(function (x, y) { return x - y; });
    if (!s.length) return null;
    var m = s.length >> 1;
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  }
  function hashf(i) { var x = Math.sin(i * 12.9898 + 78.233) * 43758.5453; return x - Math.floor(x); }

  // ------------------------------------------------------------------ number formatting
  function fmtNum(v, dec) {
    if (!isNum(v)) return v === null || v === undefined ? '' : String(v);
    var nf = opts.numberFormat;
    if (dec === undefined || dec === null) dec = autoDec(v);
    var s = Math.abs(v).toFixed(dec);
    var parts = s.split('.');
    var ip = parts[0];
    if (nf.thousands && ip.length > 3) ip = ip.replace(/\B(?=(\d{3})+(?!\d))/g, nf.thousands);
    s = ip + (parts[1] ? nf.decimal + parts[1] : '');
    return (v < 0 && Number(s.replace(/[^0-9]/g, '')) !== 0 ? nf.minus : '') + s;
  }
  function autoDec(v) {
    if (Number.isInteger(v)) return 0;
    var a = Math.abs(v);
    if (a >= 100) return 1;
    if (a >= 1) return Math.min(4, decimalsOf(v));
    return Math.min(Math.max(2, 1 - Math.floor(Math.log10(a)) + 2), 6, Math.max(2, decimalsOf(v)));
  }
  function decimalsOf(v) {
    var s = String(v);
    if (s.indexOf('e') >= 0) return 4;
    var i = s.indexOf('.');
    return i < 0 ? 0 : s.length - i - 1;
  }
  /* whole-number steps for exponent axes: 1, 2, 4, 5, 8, 10, 20, ... */
  function intStep(step) {
    var c = [1, 2, 4, 5, 8, 10, 20, 25, 50, 100];
    for (var i = 0; i < c.length; i++) if (c[i] >= step - 0.5) return c[i];
    return Math.ceil(step);
  }
  function isWhole(v) { return Math.abs(v - Math.round(v)) < 1e-9; }
  function expText(v, dec) { return fmtNum(isWhole(v) ? Math.round(v) : v, isWhole(v) ? 0 : dec); }
  /* tick exponents drop trailing zeros: 2^29.5, not 2^29.50 */
  function tickExp(v, dec) { var s = expText(v, dec), d = opts.numberFormat.decimal; return s.indexOf(d) >= 0 ? s.replace(/0+$/, '').replace(new RegExp('\\' + d + '$'), '') : s; }
  function stepDec(step) {
    if (!isNum(step) || step <= 0) return 0;
    var d = Math.max(0, -Math.floor(Math.log10(step) + 1e-9));
    if (Math.abs(Math.round(step * Math.pow(10, d)) - step * Math.pow(10, d)) > 1e-6) d += 1;
    return Math.min(d, 6);
  }
  function cellText(v) {
    if (v === null || v === undefined || v === '') return '';
    if (typeof v === 'boolean') return v ? 'yes' : 'no';
    if (!isNum(v)) return String(v);
    v = parseFloat(v.toPrecision(12)); // drop float noise from sums (57.730000000001)
    if (Number.isInteger(v)) return fmtNum(v, 0);
    var a = Math.abs(v), d;
    if (a >= 1) d = Math.min(decimalsOf(v), 4);
    else d = Math.min(decimalsOf(v), Math.max(4, 3 - Math.floor(Math.log10(a))));
    return fmtNum(v, d);
  }

  // ------------------------------------------------------------------ rich text (2^k)
  var POW = /(\d+|[A-Za-z])\^(\{[^{}]*\}|[\u2212-]?\d+(?:\.\d+)?|[A-Za-z](?![A-Za-z0-9]))/g;
  function rich(str) {
    if (Array.isArray(str)) return str;
    str = str === null || str === undefined ? '' : String(str);
    var segs = [], last = 0, m;
    POW.lastIndex = 0;
    while ((m = POW.exec(str))) {
      var pre = m.index > 0 ? str.charAt(m.index - 1) : '';
      if (pre && /[\w.^\\]/.test(pre)) continue;
      segs.push({ t: str.slice(last, m.index) + m[1] });
      var e = m[2].charAt(0) === '{' ? m[2].slice(1, -1) : m[2];
      segs.push({ t: e.replace(/^-/, '\u2212'), sup: true });
      last = m.index + m[0].length;
    }
    segs.push({ t: str.slice(last) });
    return segs.filter(function (s) { return s.t !== ''; });
  }
  function richText(segs) { return rich(segs).map(function (s) { return s.sup ? '^' + s.t : s.t; }).join(''); }
  function setRich(textEl, str) {
    var segs = rich(str), up = false, fs = opts.fontSize, shift = Math.round(fs * 0.42);
    while (textEl.firstChild) textEl.removeChild(textEl.firstChild);
    segs.forEach(function (s) {
      var ts = svg('tspan', null, textEl);
      if (s.sup && !up) { ts.setAttribute('dy', -shift); ts.setAttribute('class', 'c-sup'); up = true; }
      else if (s.sup) { ts.setAttribute('class', 'c-sup'); }
      else if (!s.sup && up) { ts.setAttribute('dy', shift); up = false; }
      ts.textContent = s.t;
    });
    return textEl;
  }
  function richNode(str, parent) {
    var frag = document.createDocumentFragment();
    rich(str).forEach(function (s) {
      if (s.sup) h('sup', null, frag, s.t);
      else frag.appendChild(document.createTextNode(s.t));
    });
    if (parent) parent.appendChild(frag);
    return frag;
  }

  // ------------------------------------------------------------------ scales
  function niceStep(span, n) {
    if (!(span > 0)) return 1;
    var raw = span / Math.max(1, n), p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
    var nf = f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10;
    return nf * p;
  }
  function tf(type) {
    if (type === 'log2') return { f: function (v) { return v > 0 ? Math.log2(v) : NaN; }, i: function (t) { return Math.pow(2, t); } };
    if (type === 'log10') return { f: function (v) { return v > 0 ? Math.log10(v) : NaN; }, i: function (t) { return Math.pow(10, t); } };
    return { f: function (v) { return v; }, i: function (t) { return t; } };
  }
  /* makeScale(axisSpec, values, pxLength, {zero, pad, horizontal}) -> scale */
  function makeScale(ax, values, len, o) {
    ax = ax || {}; o = o || {};
    var type = ax.scale || 'linear';
    if (type === 'time') return makeTimeScale(ax, values, len);
    var T = tf(type);
    var raw = values.filter(isNum);
    var allInt = raw.length > 0 && raw.every(function (v) { return isWhole(v); });
    var tv = values.map(T.f).filter(isNum);
    var e = extent(tv);
    var fixedLo = isNum(ax.min) ? T.f(ax.min) : null, fixedHi = isNum(ax.max) ? T.f(ax.max) : null;
    if (!e) e = [0, 1];
    var lo = fixedLo !== null ? fixedLo : e[0], hi = fixedHi !== null ? fixedHi : e[1];
    if (o.zero && type === 'linear') { if (fixedLo === null && lo > 0) lo = 0; if (fixedHi === null && hi < 0) hi = 0; }
    if (hi === lo) { var d = type === 'linear' ? (Math.abs(lo) || 1) * 0.1 : 0.5; if (fixedLo === null) lo -= d; if (fixedHi === null) hi += d; }
    var nTicks = Math.max(2, Math.round(len / (o.horizontal ? 78 : 46)));
    var ticks = [], step;
    if ((type === 'log2' || type === 'log10') && o.exact) {
      var spl = hi - lo, pdl = o.pad || 0;
      if (fixedLo === null) lo -= spl * pdl;
      if (fixedHi === null) hi += spl * pdl;
    }
    if (type === 'log2' || type === 'log10') {
      if (!o.exact && fixedLo === null) lo = (hi - lo > 1.5) ? Math.floor(lo) : lo - (hi - lo) * 0.06;
      if (!o.exact && fixedHi === null) hi = (hi - lo > 1.5) ? Math.ceil(hi) : hi + (hi - lo) * 0.06;
      var k0 = Math.ceil(lo - 1e-9), k1 = Math.floor(hi + 1e-9), span = k1 - k0;
      if (span >= 1) {
        step = Math.max(1, Math.ceil((span + 1) / nTicks));
        for (var k = k0; k <= k1 + 1e-9; k += step) ticks.push(k);
        if (type === 'log10' && span <= 1 && nTicks >= 4) {
          ticks = [];
          for (var kk = Math.floor(lo); kk <= Math.ceil(hi); kk++) [1, 2, 5].forEach(function (m) {
            var t = kk + Math.log10(m); if (t >= lo - 1e-9 && t <= hi + 1e-9) ticks.push(t);
          });
        }
      } else {
        step = niceStep(hi - lo, nTicks);
        for (var t = Math.ceil(lo / step) * step; t <= hi + 1e-9; t += step) ticks.push(+t.toFixed(10));
      }
    } else if (o.exact) {
      var sp = hi - lo, pd = o.pad || 0;
      if (fixedLo === null) lo -= sp * pd;
      if (fixedHi === null) hi += sp * pd;
      step = niceStep(hi - lo, nTicks);
      if (type === 'pow2' && hi - lo >= 3) step = intStep(step);
      if ((allInt || o.integer) && step < 1) step = 1;
      for (var t3 = Math.ceil(lo / step - 1e-9) * step; t3 <= hi + step * 1e-6; t3 += step) ticks.push(+t3.toFixed(10));
    } else {
      step = niceStep(hi - lo, nTicks);
      if (type === 'pow2' && hi - lo >= 3) step = intStep(step);
      if ((allInt || o.integer) && step < 1) step = 1;
      var pad = o.pad === undefined ? 0 : o.pad;
      if (fixedLo === null) lo = Math.floor((lo - (hi - lo) * pad) / step + 1e-9) * step;
      if (fixedHi === null) hi = Math.ceil((hi + (hi - lo) * pad) / step - 1e-9) * step;
      for (var t2 = Math.ceil(lo / step - 1e-9) * step; t2 <= hi + step * 1e-6; t2 += step) ticks.push(+t2.toFixed(10));
    }
    // Never fewer than three ticks: a scale cannot be read from one or two. Finer nice steps are
    // tried until three fall inside the axis (integer axes stay on integers).
    var intOnly = (allInt || o.integer) && type !== 'log2' && type !== 'log10';
    if (ticks.length < 3 && hi > lo) {
      if (type === 'log10' && Math.floor(hi + 1e-9) - Math.ceil(lo - 1e-9) >= 0) {
        var t125 = [];
        for (var kq = Math.floor(lo); kq <= Math.ceil(hi); kq++) [1, 2, 5].forEach(function (m) {
          var tq = kq + Math.log10(m); if (tq >= lo - 1e-9 && tq <= hi + 1e-9) t125.push(tq);
        });
        if (t125.length >= 3) ticks = t125;
      }
      for (var nq = nTicks + 1; ticks.length < 3 && nq <= 14; nq++) {
        var stq = niceStep(hi - lo, nq);
        if (intOnly && stq < 1) break;
        var tk = [];
        for (var tq2 = Math.ceil(lo / stq - 1e-9) * stq; tq2 <= hi + stq * 1e-6; tq2 += stq) tk.push(+tq2.toFixed(10));
        if (tk.length >= 3) { ticks = tk; step = stq; }
      }
    }
    // An explicit tick list (raw values, any scale): "ticks": [100, 500, 1000, 5000]. Values
    // outside the axis are dropped (set min/max to include them); labels are plain numbers.
    var given = Array.isArray(ax.ticks) ? ax.ticks.filter(isNum) : null, givenDec = 0;
    if (given && given.length) {
      var gt = given.map(function (v) { return { v: v, t: T.f(v) }; }).filter(function (q) { return isNum(q.t) && q.t >= lo - 1e-9 && q.t <= hi + 1e-9; });
      if (gt.length) {
        ticks = gt.map(function (q) { return q.t; });
        given.forEach(function (v) { var m = String(v).split('.')[1]; if (m) givenDec = Math.max(givenDec, m.length); });
      } else given = null;
    } else given = null;
    var dec = given && type === 'linear' ? givenDec : stepDec(step);
    var unit = ax.unit || '';
    var plain = ax.ticks === 'plain' || !!given;
    var names = o.labels || null;
    function named(v) {
      if (!names) return null;
      var k = isWhole(v) ? String(Math.round(v)) : String(+v.toFixed(10));
      return Object.prototype.hasOwnProperty.call(names, k) ? names[k] : null;
    }
    function label(t) {
      var nm = named(T.i(t));
      if (nm !== null) return nm;
      if (type === 'pow2') return plain ? fmtNum(Math.pow(2, t)) : [{ t: '2' }, { t: tickExp(t, dec), sup: true }];
      if (type === 'log2') {
        var v = Math.pow(2, t);
        if (plain) return (unit === '$' ? '$' : '') + fmtNum(v, given ? givenDec : v >= 1 ? 0 : 3);
        return [{ t: '2' }, { t: tickExp(t, dec), sup: true }];
      }
      if (type === 'log10') {
        var v10 = Math.pow(10, t);
        if (v10 >= 1e6 || v10 < 1e-3) return [{ t: '10' }, { t: fmtNum(Math.round(t)), sup: true }];
        var s = fmtNum(v10, given ? givenDec : v10 >= 1 ? 0 : Math.max(0, -Math.floor(t)));
        return (unit === '$' ? '$' : '') + s;
      }
      return (unit === '$' ? '$' : '') + fmtNum(t, dec);
    }
    var sc = {
      type: type, lo: lo, hi: hi, len: len, f: T.f, inv: T.i, step: step, dec: dec, named: !!names,
      map: function (v) { var t = T.f(v); return (t - lo) / (hi - lo) * len; },
      mapT: function (t) { return (t - lo) / (hi - lo) * len; },
      invert: function (px) { return T.i(lo + px / len * (hi - lo)); },
      ticks: ticks.map(function (t) { return { t: t, label: label(t) }; }),
      fmt: function (v) { // readout formatting of a raw value
        if (!isNum(v)) return '';
        var nm2 = named(v);
        if (nm2 !== null) return nm2;
        if (type === 'pow2') return [{ t: '2' }, { t: expText(v, Math.max(2, dec)), sup: true }];
        if (isNum(ax.decimals)) return (unit === '$' ? '$' : '') + fmtNum(v, ax.decimals);
        return unit === '$' ? money(v) : cellText(v);
      },
      inDomain: function (v) { var t = T.f(v); return isNum(t) && t >= lo - 1e-9 && t <= hi + 1e-9; }
    };
    return sc;
  }
  function makeTimeScale(ax, values, len) {
    var ms = values.map(toTime).filter(isNum);
    var e = extent(ms) || [0, 3600e3];
    var lo = e[0], hi = e[1], span = Math.max(hi - lo, 60e3);
    lo -= span * 0.01; hi += span * 0.01;
    var H = 3600e3, steps = [H, 2 * H, 3 * H, 6 * H, 12 * H, 24 * H];
    var n = Math.max(2, Math.round(len / 70)), step = steps[steps.length - 1];
    for (var i = 0; i < steps.length; i++) if ((hi - lo) / steps[i] <= n) { step = steps[i]; break; }
    var ticks = [];
    for (var t = Math.ceil(lo / step) * step; t <= hi; t += step) {
      var d = new Date(t), hh = d.getUTCHours();
      var lab = hh === 0 ? (d.getUTCDate() + ' ' + MONTHS[d.getUTCMonth()]) : (pad2(hh) + ':00');
      ticks.push({ t: t, label: lab, day: hh === 0 });
    }
    return {
      type: 'time', lo: lo, hi: hi, len: len, f: toTime, inv: function (t) { return t; },
      map: function (v) { return (toTime(v) - lo) / (hi - lo) * len; },
      mapT: function (t) { return (t - lo) / (hi - lo) * len; },
      invert: function (px) { return lo + px / len * (hi - lo); },
      ticks: ticks, fmt: function (v) { return fmtTime(toTime(v)); },
      inDomain: function () { return true; }
    };
  }
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function toTime(v) { if (isNum(v)) return v; if (typeof v === 'string') { var t = Date.parse(v); return isNaN(t) ? NaN : t; } return NaN; }
  function fmtTime(t) {
    if (!isNum(t)) return '';
    var d = new Date(t);
    return d.getUTCFullYear() + '-' + pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate()) + ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes()) + ' UTC';
  }

  // ------------------------------------------------------------------ spec helpers
  function roleCols(spec) {
    var r = {}, roles = spec.roles || {};
    Object.keys(roles).forEach(function (k) { r[k] = roles[k]; });
    ['x', 'y'].forEach(function (a) { if (r[a] === undefined && spec[a] && spec[a].col) r[a] = spec[a].col; });
    return r;
  }
  function refList(spec) {
    var out = [];
    function add(x) {
      if (x === null || x === undefined) return;
      if (Array.isArray(x)) { x.forEach(add); return; }
      if (isNum(x)) out.push({ kind: 'value', value: x });
      else if (typeof x === 'object') out.push(x);
    }
    add(spec.reference);
    if (spec.roles && isNum(spec.roles.reference)) add(spec.roles.reference);
    return out;
  }
  function dispName(spec, v) {
    var m = spec.labels || {};
    if (v !== null && v !== undefined && Object.prototype.hasOwnProperty.call(m, v)) return m[v];
    var sl = spec.series_labels || {};
    if (v !== null && v !== undefined && Object.prototype.hasOwnProperty.call(sl, v)) return sl[v];
    return v === null || v === undefined ? '' : String(v);
  }
  function colLabel(spec, col) {
    var cl = spec.column_labels || {};
    if (cl[col]) return cl[col];
    var sl = spec.series_labels || {};
    if (sl[col]) return sl[col];
    var rc = roleCols(spec);
    var ax = valueAxisName(spec);
    if (spec.x && spec.x.col === col && spec.x.label) return axisTitle(spec.x);
    if (spec.y && spec.y.col === col && spec.y.label) return axisTitle(spec.y);
    if ((rc.y === col || rc.value === col) && spec[ax] && spec[ax].label) return axisTitle(spec[ax]);
    if (rc.x === col && spec.x && spec.x.label) return axisTitle(spec.x);
    return col.replace(/_/g, ' ');
  }
  function axisTitle(ax) {
    if (!ax) return '';
    var t = ax.label || '';
    if (ax.unit && ax.unit !== '$' && t.indexOf('(' + ax.unit + ')') < 0) t += ' (' + ax.unit + ')';
    return t;
  }
  /* The axis title's second line: the spec's "note" ("" or false = none), else for a log axis
     the theme's scaleNotes text, unless the title already says "log". */
  function axisNote(ax) {
    if (!ax) return '';
    if (typeof ax.note === 'string') return ax.note;
    if (ax.note === false || !opts.scaleNotes) return '';
    if (/\blog/i.test((ax.label || '') + ' ' + (ax.unit || ''))) return '';
    var n = opts.scaleNotes[ax.scale];
    return typeof n === 'string' ? n : '';
  }
  /* For categorical types: which axis object describes the value axis? */
  function valueAxisName(spec) {
    var t = spec.type, rc = roleCols(spec);
    if (['interval_dots', 'bars', 'strip'].indexOf(t) < 0) return 'y';
    var vcol = rc.value, x = spec.x || {}, y = spec.y || {};
    if (vcol && x.col === vcol) return 'x';
    if (vcol && y.col === vcol) return 'y';
    var lcol = rc.label || rc.category;
    if (lcol && x.col === lcol) return 'y';
    if (lcol && y.col === lcol) return 'x';
    var xs = !!(x.scale || x.unit || isNum(x.min) || isNum(x.max)), ys = !!(y.scale || y.unit || isNum(y.min) || isNum(y.max));
    if (xs && !ys) return 'x';
    if (ys && !xs) return 'y';
    return t === 'interval_dots' ? 'x' : 'y';
  }
  function categoryAxisName(spec) { return valueAxisName(spec) === 'x' ? 'y' : 'x'; }
  function figColumns(spec) {
    var cols = [], rc = roleCols(spec);
    var order = ['label', 'category', 'group', 'series', 'x', 'start', 'end', 'bin_lo', 'bin_hi', 'observed', 'expected', 'lo', 'hi', 'value', 'y', 'xlo', 'xhi', 'ylo', 'yhi', 'count', 'stack', 'aux', 'facet', 'point_label', 'note'];
    order.concat(Object.keys(rc)).forEach(function (r) {
      var v = rc[r];
      if (typeof v === 'string') { if (cols.indexOf(v) < 0) cols.push(v); }
      else if (Array.isArray(v)) v.forEach(function (c) { if (typeof c === 'string' && cols.indexOf(c) < 0) cols.push(c); });
    });
    (spec.filter || []).forEach(function (f) { if (f && f.col && cols.indexOf(f.col) < 0) cols.push(f.col); });
    (spec.table_columns || []).forEach(function (c) { if (cols.indexOf(c) < 0) cols.push(c); });
    return cols;
  }
  function getRows(spec) {
    var ds = DATA.datasets[spec.dataset];
    if (!ds) throw new Error('dataset "' + spec.dataset + '" is not in the page data');
    var cols = ds.columns;
    figColumns(spec).forEach(function (c) {
      if (cols.indexOf(c) < 0) throw new Error('column "' + c + '" is not in dataset ' + spec.dataset);
    });
    var rows = ds.rows.map(function (r) { var o = {}; cols.forEach(function (c, i) { o[c] = r[i]; }); return o; });
    var all = rows;
    (spec.filter || []).forEach(function (f) {
      if (!f || !f.col) return;
      rows = rows.filter(function (r) {
        var v = r[f.col];
        if ('eq' in f) return v === f.eq;
        if ('ne' in f) return v !== f.ne;
        if ('in' in f) return f['in'].indexOf(v) >= 0;
        if ('nin' in f) return f.nin.indexOf(v) < 0;
        if ('lt' in f) return v < f.lt;
        if ('lte' in f) return v <= f.lte;
        if ('gt' in f) return v > f.gt;
        if ('gte' in f) return v >= f.gte;
        if ('notnull' in f) return v !== null && v !== undefined;
        throw new Error('unknown filter on column ' + f.col);
      });
    });
    rows.all = all;
    return rows;
  }
  /* Fixed colour roles (review/figures-plan.md, section 3). Slots 1, 2, 3 and 5 belong to the
     providers in every theme and every figure; a theme's colorMap is merged over this map, so a
     theme cannot drop a provider. Slot 4 is the accent (the finding's marks), 6 a dark neutral,
     7 the law (grey, dashed), 8 the warning hue. */
  var PROVIDER_SLOTS = { 'Salad': 1, 'Vast': 2, 'RunPod': 3, 'Salad and Vast': 5 };
  var DEF_SLOT = 4;                          // marks of a figure with no series
  var AUTO_SLOTS = [4, 6, 8, 7, 5, 3, 2, 1]; // unnamed series never start on a provider slot
  /* Stable colour slots: spec.colors, then the colorMap (providers), then the first free slot in
     AUTO_SLOTS order by first appearance in the unfiltered data. */
  function colorSlots(spec, names) {
    var map = {}, used = [], cm = opts.colorMap || {}, sc = spec.colors || {};
    names.forEach(function (n) {
      var s = isNum(sc[n]) ? sc[n] : isNum(cm[n]) ? cm[n] : null;
      if (s !== null) { map[n] = s; used.push(s); }
    });
    names.forEach(function (n) {
      if (map[n] !== undefined) return;
      var free = AUTO_SLOTS.filter(function (k) { return used.indexOf(k) < 0; });
      map[n] = free.length ? free[0] : 8; used.push(map[n]);
    });
    return map;
  }
  /* the slot of a row/category highlight's legend key: the one series' own slot (so the key
     matches the marks), null (neutral ink) when several series share the figure */
  function hlSlot(names, slots) { return names && names.length > 1 ? null : names && names.length ? slots[names[0]] : DEF_SLOT; }

  // ------------------------------------------------------------------ chart scaffold
  function Ctx(fig, box, spec) {
    this.fig = fig; this.box = box; this.spec = spec; this.id = spec.id;
    this.focus = []; this.focusIndex = -1;
    this.labels = [];          // reference / zone label requests, placed after the marks
    this.hl = makeHighlight(spec);
  }
  Ctx.prototype.measure = function (str, cls) {
    var key = (cls || '') + '|' + richText(str);
    this.cache = this.cache || {};
    if (this.cache[key] !== undefined) return this.cache[key];
    var t = this.measurer;
    t.setAttribute('class', cls || 'c-label');
    setRich(t, str);
    var w = t.getComputedTextLength ? t.getComputedTextLength() : richText(str).length * opts.fontSize * 0.55;
    if (!(w > 0)) w = richText(str).length * opts.fontSize * 0.55;
    this.cache[key] = w;
    return w;
  };
  /* the rendered font size (px) of a chart text class, for line heights */
  Ctx.prototype.fontPx = function (cls) {
    this.fcache = this.fcache || {};
    if (this.fcache[cls] !== undefined) return this.fcache[cls];
    var t = this.measurer, fs = NaN;
    if (t && window.getComputedStyle) { t.setAttribute('class', cls || 'c-label'); fs = parseFloat(window.getComputedStyle(t).fontSize); }
    return (this.fcache[cls] = fs > 0 ? fs : opts.fontSize);
  };
  Ctx.prototype.text = function (parent, x, y, str, cls, anchor, base) {
    var t = svg('text', { x: x, y: y, 'class': cls || 'c-label', 'text-anchor': anchor || 'start', 'dominant-baseline': base || null }, parent);
    setRich(t, str);
    return t;
  };

  function scaffold(ctx, width, height) {
    var host = ctx.box;
    while (host.firstChild) host.removeChild(host.firstChild);
    var legend = h('div', 'c-legend');
    var wrap = h('div', 'c-plot');
    ctx.legendEl = legend;
    if (opts.legend === 'bottom') { host.appendChild(wrap); host.appendChild(legend); }
    else { host.appendChild(legend); host.appendChild(wrap); }
    var s = svg('svg', { 'class': 'c-svg', width: width, height: height, viewBox: '0 0 ' + width + ' ' + height, role: 'img', tabindex: '0', focusable: 'true' }, wrap);
    var desc = richText(ctx.spec.title || ctx.spec.id);
    if (ctx.spec.reads) desc += '. ' + richText(ctx.spec.reads);
    s.setAttribute('aria-label', desc.replace(/\.\s*\./g, '.') + '. Use the arrow keys to read values; the data table below lists every value.');
    ctx.svg = s;
    ctx.measurer = svg('text', { x: -1000, y: -1000, 'class': 'c-label', 'aria-hidden': 'true' }, s);
    ctx.measurer.style.visibility = 'hidden';
    ctx.tip = h('div', 'c-tip', wrap);
    ctx.tip.setAttribute('role', 'status');
    ctx.tip.hidden = true;
    ctx.wrap = wrap;
    return s;
  }
  function resizeSvg(ctx, height) {
    ctx.svg.setAttribute('height', height);
    ctx.svg.setAttribute('viewBox', '0 0 ' + ctx.width + ' ' + height);
  }

  // ------------------------------------------------------------------ legend
  function legendItem(ctx, kind, slot, label, extraCls, itemCls) {
    var it = h('span', 'c-legend-item' + (itemCls || ''), ctx.legendEl);
    var key = h('span', 'c-key c-key-' + kind + (slot ? ' c-s' + slot : '') + (extraCls ? ' ' + extraCls : ''), it);
    key.setAttribute('aria-hidden', 'true');
    var lab = h('span', 'c-legend-label', it);
    richNode(label, lab);
    return it;
  }

  // ------------------------------------------------------------------ axes
  function gridMode() {
    var g = opts.grid;
    if (g === 'y') return 'value';
    if (g === 'xy' || g === 'x') return 'both';
    return g;
  }
  function tickDir() { return opts.ticks === 'in' ? -1 : 1; }
  function drawXAxis(ctx, g, sc, plot, o) {
    o = o || {};
    var y0 = plot.y + plot.h, tl = opts.ticks === 'none' ? 0 : opts.tickLength * tickDir();
    var ax = svg('g', { 'class': 'c-axis c-axis-x' }, g);
    if (o.grid) sc.ticks.forEach(function (tk) {
      var x = plot.x + sc.mapT(tk.t);
      svg('line', { x1: x, x2: x, y1: plot.y, y2: plot.y + plot.h, 'class': 'c-grid' + (tk.day ? ' c-grid-major' : '') }, ax);
    });
    var lo = plot.x, hi = plot.x + plot.w;
    if (opts.frame === 'range' && o.dataExtent) { lo = plot.x + Math.max(0, sc.map(o.dataExtent[0])); hi = plot.x + Math.min(plot.w, sc.map(o.dataExtent[1])); }
    var yoff = opts.frame === 'range' ? 4 : 0;
    if (opts.frame !== 'none' && !o.noLine) svg('line', { x1: lo, x2: hi, y1: y0 + yoff, y2: y0 + yoff, 'class': 'c-domain' }, ax);
    var last = [-Infinity, -Infinity], rows = 1;
    sc.ticks.forEach(function (tk) {
      var x = plot.x + sc.mapT(tk.t);
      if (x < plot.x - 1 || x > plot.x + plot.w + 1) return;
      if (tl) svg('line', { x1: x, x2: x, y1: y0 + yoff, y2: y0 + yoff + tl, 'class': 'c-tick' }, ax);
      if (o.noLabels) return;
      var w = ctx.measure(tk.label, 'c-tick-label');
      var anchor = 'middle', lx = x;
      if (x - w / 2 < 0) { anchor = 'start'; lx = Math.max(x - 4, 0); }
      if (x + w / 2 > ctx.width) { anchor = 'end'; lx = Math.min(x + 4, ctx.width); }
      var left = anchor === 'middle' ? lx - w / 2 : anchor === 'start' ? lx : lx - w;
      // overlapping numbers are dropped (the grid carries them); named ticks go to a second row
      var row = left >= last[0] + 6 ? 0 : (sc.named && left >= last[1] + 6 ? 1 : -1);
      if (row < 0) return;
      last[row] = left + w;
      rows = Math.max(rows, row + 1);
      ctx.text(ax, lx, y0 + yoff + Math.max(tl, 0) + opts.fontSize + 3 + row * (opts.fontSize + 3), tk.label, 'c-tick-label', anchor);
    });
    if (o.title || o.note) {
      var ty = y0 + yoff + Math.max(tl, 0) + opts.fontSize * 2 + 10 + (rows - 1) * (opts.fontSize + 3);
      axisTitleX(ctx, ax, titleLines(ctx, o.title, o.note, ctx.width - 4), ty, plot);
    }
    return ax;
  }
  /* x-axis title kept inside the chart: centred (or end-aligned) and clamped to the svg; lines
     come from titleLines (the title wrapped to the chart width, then its note), never truncated. */
  function axisTitleX(ctx, ax, lines, ty, plot) {
    var W = ctx.width;
    if (!Array.isArray(lines)) lines = titleLines(ctx, lines, '', W - 4);
    lines.forEach(function (ln, k) {
      var lw = ctx.measure(ln.t, ln.cls), y = ty + k * (opts.fontSize + 3);
      if (opts.xTitle === 'end') {
        var xe = Math.min(plot.x + plot.w, W);
        if (xe - lw < 0) ctx.text(ax, 0, y, ln.t, ln.cls, 'start');
        else ctx.text(ax, xe, y, ln.t, ln.cls, 'end');
      } else {
        var cx = plot.x + plot.w / 2;
        if (lw >= W) ctx.text(ax, 0, y, ln.t, ln.cls, 'start');
        else ctx.text(ax, clamp(cx, lw / 2, W - lw / 2), y, ln.t, ln.cls, 'middle');
      }
    });
  }
  // ------------------------------------------------------------------ text wrapping
  /* Word wrap of a (rich) string to maxW px over the fewest lines, balanced; never truncates:
     a word wider than maxW gets a line of its own. */
  function wrapText(ctx, str, maxW, cls) {
    str = str === null || str === undefined ? '' : String(str);
    var words = str.split(/\s+/).filter(Boolean);
    if (!words.length) return [];
    var one = words.join(' '), full = ctx.measure(one, cls);
    if (full <= maxW) return [one];
    function greedy(lim) {
      var lines = [], cur = '';
      words.forEach(function (w) {
        var t = cur ? cur + ' ' + w : w;
        if (!cur || ctx.measure(t, cls) <= lim) cur = t; else { lines.push(cur); cur = w; }
      });
      if (cur) lines.push(cur);
      return lines;
    }
    var best = greedy(maxW), n = best.length, lo = full / n, hi = maxW;
    for (var i = 0; i < 8 && n > 1; i++) {
      var mid = (lo + hi) / 2, g = greedy(mid);
      if (g.length <= n) { hi = mid; best = g; } else lo = mid;
    }
    return best;
  }
  /* An axis title as lines: the title wrapped to maxW, then its note (smaller, muted). */
  function titleLines(ctx, title, note, maxW) {
    var out = [];
    wrapText(ctx, title, maxW, 'c-axis-title').forEach(function (l) { out.push({ t: l, cls: 'c-axis-title' }); });
    wrapText(ctx, note, maxW, 'c-axis-note').forEach(function (l) { out.push({ t: l, cls: 'c-axis-title c-axis-note' }); });
    return out;
  }
  function lineH() { return opts.fontSize + 3; }
  /* y-axis title lines for a value axis: wrapped to the svg width (title above the axis) or to
     the plot height (rotated title at the side). */
  function yTitleLines(ctx, ax, plotH) {
    return titleLines(ctx, axisTitle(ax), axisNote(ax), opts.yTitle === 'side' ? Math.max(60, plotH) : ctx.width - 2);
  }
  /* how far a line's exponents rise (setRich's shift), so a rotated title keeps them inside */
  function supShift(str) { return rich(str).some(function (s) { return s.sup; }) ? Math.round(opts.fontSize * 0.42) : 0; }
  function sideTitleW(lines) {
    if (opts.yTitle !== 'side' || !lines.length) return 0;
    return lines.length * lineH() + 5 + lines.reduce(function (a, ln) { return a + supShift(ln.t); }, 0);
  }
  function drawYAxis(ctx, g, sc, plot, o) {
    o = o || {};
    var x0 = plot.x, tl = opts.ticks === 'none' ? 0 : opts.tickLength * tickDir();
    var ax = svg('g', { 'class': 'c-axis c-axis-y' }, g);
    if (o.grid) sc.ticks.forEach(function (tk) {
      var y = plot.y + plot.h - sc.mapT(tk.t);
      svg('line', { x1: plot.x, x2: plot.x + plot.w, y1: y, y2: y, 'class': 'c-grid' }, ax);
    });
    var lo = plot.y + plot.h, hi = plot.y;
    if (opts.frame === 'range' && o.dataExtent) { lo = plot.y + plot.h - Math.max(0, sc.map(o.dataExtent[0])); hi = plot.y + plot.h - Math.min(plot.h, sc.map(o.dataExtent[1])); }
    var xoff = opts.frame === 'range' ? -4 : 0;
    if (opts.frame !== 'none' && !o.noLine) svg('line', { x1: x0 + xoff, x2: x0 + xoff, y1: lo, y2: hi, 'class': 'c-domain' }, ax);
    var lastY = Infinity;
    sc.ticks.forEach(function (tk) {
      var y = plot.y + plot.h - sc.mapT(tk.t);
      if (y < plot.y - 1 || y > plot.y + plot.h + 1) return;
      if (tl) svg('line', { x1: x0 + xoff, x2: x0 + xoff - tl, y1: y, y2: y, 'class': 'c-tick' }, ax);
      if (Math.abs(lastY - y) < opts.fontSize + 2) return;
      lastY = y;
      ctx.text(ax, x0 + xoff - Math.max(tl, 0) - 4, y + opts.fontSize * 0.35, tk.label, 'c-tick-label', 'end');
    });
    var lines = o.lines || (o.title || o.note ? titleLines(ctx, o.title, o.note, opts.yTitle === 'side' ? plot.h : ctx.width - 2) : []);
    var n = lines.length, lh = lineH(), sx = opts.fontSize + (o.titleX || 0);
    lines.forEach(function (ln, k) {
      if (opts.yTitle === 'side') {
        sx += (k ? lh : 0) + supShift(ln.t);
        var t = ctx.text(ax, 0, 0, ln.t, ln.cls, 'middle');
        t.setAttribute('transform', 'translate(' + sx + ',' + (plot.y + plot.h / 2) + ') rotate(-90)');
      } else {
        ctx.text(ax, Math.max(0, o.titleX === undefined ? 0 : o.titleX), plot.y - 18 - (n - 1 - k) * lh, ln.t, ln.cls, 'start');
      }
    });
    return ax;
  }
  function yTickWidth(ctx, sc) {
    var w = 0;
    sc.ticks.forEach(function (tk) { w = Math.max(w, ctx.measure(tk.label, 'c-tick-label')); });
    return Math.ceil(w);
  }
  function plotFrame(ctx, g, plot) {
    if (opts.frame === 'box') svg('rect', { x: plot.x, y: plot.y, width: plot.w, height: plot.h, 'class': 'c-frame' }, g);
  }
  /* space above the plot for n title lines (top titles); n defaults to 1 */
  function topPad(n) { n = n === undefined ? 1 : n; return opts.yTitle === 'side' ? 12 : opts.fontSize + 24 + Math.max(0, n - 1) * lineH(); }
  /* space below the plot: tick labels and n x-title lines (true = 1) */
  function bottomPad(n) {
    n = n === true ? 1 : (n || 0);
    return Math.max(opts.ticks === 'out' ? opts.tickLength : 0, 0) + opts.fontSize + 6 + (n ? opts.fontSize + 10 + (n - 1) * lineH() : 0) + (opts.frame === 'range' ? 4 : 0);
  }

  // ------------------------------------------------------------------ tooltip + focus
  function tipShow(ctx, px, py, rows, title) {
    if (!opts.tooltip) return;
    var tip = ctx.tip;
    while (tip.firstChild) tip.removeChild(tip.firstChild);
    if (title !== undefined && title !== null && title !== '') richNode(title, h('div', 'c-tip-title', tip));
    rows.forEach(function (r) {
      var line = h('div', 'c-tip-row', tip);
      if (r.slot || r.kind) h('span', 'c-key c-key-' + (r.kind || 'line') + (r.slot ? ' c-s' + r.slot : '') + (r.cls ? ' ' + r.cls : ''), line).setAttribute('aria-hidden', 'true');
      richNode(r.value, h('span', 'c-tip-value', line));
      if (r.label) richNode(r.label, h('span', 'c-tip-label', line));
    });
    tip.hidden = false;
    var W = ctx.wrap.clientWidth || ctx.width, tw = tip.offsetWidth, th = tip.offsetHeight;
    var x = px + 14, y = py - th - 10;
    if (x + tw > W) x = Math.max(0, px - tw - 14);
    if (y < 0) y = Math.min(py + 14, Math.max(0, (ctx.height || 300) - th));
    tip.style.left = x + 'px'; tip.style.top = y + 'px';
  }
  function tipHide(ctx) { if (ctx.tip) ctx.tip.hidden = true; }
  function pointerPos(ctx, ev) {
    var r = ctx.svg.getBoundingClientRect();
    var sx = r.width ? ctx.width / r.width : 1;
    return { x: (ev.clientX - r.left) * sx, y: (ev.clientY - r.top) * sx };
  }
  /* items: [{x, y, show(), hide?()}] ; nearest by distance (or by x when byX) */
  function bindHover(ctx, items, o) {
    o = o || {};
    ctx.focus = items;
    var s = ctx.svg, hl = svg('g', { 'class': 'c-hover' }, s);
    ctx.hoverLayer = hl;
    function pick(p) {
      var best = -1, bd = Infinity;
      items.forEach(function (it, i) {
        var d = o.byX ? Math.abs(it.x - p.x) : (it.hit ? it.hit(p) : Math.hypot(it.x - p.x, it.y - p.y));
        if (d < bd) { bd = d; best = i; }
      });
      if (o.maxDist && bd > o.maxDist) return -1;
      return best;
    }
    function activate(i, p, silent) {
      while (hl.firstChild) hl.removeChild(hl.firstChild);
      ctx.focusIndex = i;
      if (i < 0) { tipHide(ctx); if (!silent && o.onLeave) o.onLeave(); return; }
      var it = items[i];
      it.show(hl, p || { x: it.x, y: it.y });
      if (!silent && o.onActivate) o.onActivate(it);
    }
    ctx.activate = activate;
    if (o.cursorKey) {
      ctx.cursor = function (xv) {
        if (xv === null || xv === undefined) { activate(-1, null, true); return; }
        var best = -1, bd = Infinity;
        items.forEach(function (it, i) { var d = Math.abs(it[o.cursorKey] - xv); if (d < bd) { bd = d; best = i; } });
        activate(best, null, true);
      };
    }
    s.addEventListener('pointermove', function (ev) { var p = pointerPos(ctx, ev); activate(pick(p), p); });
    s.addEventListener('pointerleave', function () { activate(-1); });
    s.addEventListener('focus', function () { if (items.length) activate(ctx.focusIndex >= 0 ? ctx.focusIndex : items.length - 1); });
    s.addEventListener('blur', function () { activate(-1); });
    s.addEventListener('keydown', function (ev) {
      if (!items.length) return;
      var i = ctx.focusIndex < 0 ? items.length - 1 : ctx.focusIndex;
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') i = Math.min(items.length - 1, i + 1);
      else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') i = Math.max(0, i - 1);
      else if (ev.key === 'Home') i = 0;
      else if (ev.key === 'End') i = items.length - 1;
      else if (ev.key === 'Escape') { activate(-1); return; }
      else return;
      ev.preventDefault();
      activate(i);
    });
  }

  // ------------------------------------------------------------------ marks helpers
  function linePath(pts, step) {
    var d = '', prev = null;
    pts.forEach(function (p) {
      if (!p || !isNum(p[0]) || !isNum(p[1])) { prev = null; return; }
      if (!prev) d += 'M' + p[0].toFixed(1) + ',' + p[1].toFixed(1);
      else if (step) d += 'H' + p[0].toFixed(1) + 'V' + p[1].toFixed(1);
      else d += 'L' + p[0].toFixed(1) + ',' + p[1].toFixed(1);
      prev = p;
    });
    return d;
  }
  function areaPath(top, bottom) {
    var pts = top.filter(function (p) { return isNum(p[0]) && isNum(p[1]); });
    var bot = bottom.filter(function (p) { return isNum(p[0]) && isNum(p[1]); });
    if (!pts.length || !bot.length) return '';
    return 'M' + pts.map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join('L') +
      'L' + bot.reverse().map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join('L') + 'Z';
  }
  function barPath(x, y, w, hgt, dir) {
    // rectangle with 4px rounded data end; dir: 'up' | 'right'
    var r = Math.min(isNum(opts.barRadius) ? Math.max(0, opts.barRadius) : 4, (dir === 'up' ? w : hgt) / 2, (dir === 'up' ? hgt : w));
    if (!(r > 0.5)) return 'M' + x + ',' + y + 'h' + w + 'v' + hgt + 'h' + (-w) + 'Z';
    if (dir === 'up') return 'M' + x + ',' + (y + hgt) + 'V' + (y + r) + 'Q' + x + ',' + y + ' ' + (x + r) + ',' + y + 'H' + (x + w - r) + 'Q' + (x + w) + ',' + y + ' ' + (x + w) + ',' + (y + r) + 'V' + (y + hgt) + 'Z';
    return 'M' + x + ',' + y + 'H' + (x + w - r) + 'Q' + (x + w) + ',' + y + ' ' + (x + w) + ',' + (y + r) + 'V' + (y + hgt - r) + 'Q' + (x + w) + ',' + (y + hgt) + ' ' + (x + w - r) + ',' + (y + hgt) + 'H' + x + 'Z';
  }
  /* Point marker with a shape per palette slot (secondary encoding; identity never rests on colour alone). */
  function marker(parent, slot, cx, cy, r, cls, single) {
    var k = single || !opts.shapes ? 1 : ((slot - 1) % 8) + 1;
    var a;
    if (k === 1 || k === 7) a = svg('circle', { cx: cx, cy: cy, r: r }, parent);
    else if (k === 2 || k === 8) a = svg('rect', { x: cx - r * 0.9, y: cy - r * 0.9, width: r * 1.8, height: r * 1.8 }, parent);
    else {
      var q = r * 1.25, pts;
      if (k === 3) pts = [[cx, cy - q], [cx + q, cy + q * 0.8], [cx - q, cy + q * 0.8]];
      else if (k === 4) pts = [[cx, cy - q], [cx + q, cy], [cx, cy + q], [cx - q, cy]];
      else if (k === 5) pts = [[cx - q, cy - q * 0.8], [cx + q, cy - q * 0.8], [cx, cy + q]];
      else { var t = r * 0.45; pts = [[cx - t, cy - q], [cx + t, cy - q], [cx + t, cy - t], [cx + q, cy - t], [cx + q, cy + t], [cx + t, cy + t], [cx + t, cy + q], [cx - t, cy + q], [cx - t, cy + t], [cx - q, cy + t], [cx - q, cy - t], [cx - t, cy - t]]; }
      a = svg('polygon', { points: pts.map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join(' ') }, parent);
    }
    a.setAttribute('class', (cls || 'c-dot c-mark') + ((k === 7 || k === 8) ? ' c-marker-open' : ''));
    return a;
  }
  /* A whisker (interval) with small perpendicular caps at both ends; capLo/capHi false skip a cap. */
  function whisker(parent, x1, y1, x2, y2, cls, capLo, capHi) {
    svg('line', { x1: x1, x2: x2, y1: y1, y2: y2, 'class': cls }, parent);
    var c = opts.caps;
    if (!(c > 0)) return;
    var vertical = Math.abs(x2 - x1) < Math.abs(y2 - y1);
    [[x1, y1, capLo !== false], [x2, y2, capHi !== false]].forEach(function (e) {
      if (!e[2]) return;
      if (vertical) svg('line', { x1: e[0] - c, x2: e[0] + c, y1: e[1], y2: e[1], 'class': cls + ' c-cap' }, parent);
      else svg('line', { x1: e[0], x2: e[0], y1: e[1] - c, y2: e[1] + c, 'class': cls + ' c-cap' }, parent);
    });
  }
  function shapeCls(slot, single) { return single || !opts.shapes ? '' : ' c-shape-' + (((slot - 1) % 8) + 1); }
  function dashCls(slot, single) { return single || !opts.dashes ? '' : ' c-dash-' + (((slot - 1) % 8) + 1); }

  function clipRect(ctx, plot, pad) {
    pad = pad || 1;
    var id = 'c-clip-' + ctx.id.replace(/[^\w-]/g, '_') + '-' + Math.round(plot.x) + '-' + Math.round(plot.y);
    var defs = svg('defs', null, ctx.svg);
    var cp = svg('clipPath', { id: id }, defs);
    svg('rect', { x: plot.x - pad, y: plot.y - pad - 1, width: plot.w + 2 * pad, height: plot.h + 2 * pad + 2 }, cp);
    return 'url(#' + id + ')';
  }
  function drawRefs(ctx, g, refs, plot, xs, ys, o) {
    o = o || {};
    refs.forEach(function (r, ri) {
      var cls = 'c-ref' + (r.style ? ' c-ref-' + r.style : ''), lab = r.label || '';
      if (r.kind === 'y' || (r.kind === 'value' && !o.valueIsX)) {
        if (!ys || !ys.inDomain(r.value)) return;
        var y = plot.y + plot.h - ys.map(r.value);
        svg('line', { x1: plot.x, x2: plot.x + plot.w, y1: y, y2: y, 'class': cls }, g);
        if (lab) ctx.labels.push({ kind: 'h', text: lab, y: y, x1: plot.x, x2: plot.x + plot.w, plot: plot });
      } else if (r.kind === 'x' || (r.kind === 'value' && o.valueIsX)) {
        if (!xs || !xs.inDomain(r.value)) return;
        var x = plot.x + xs.map(r.value);
        svg('line', { x1: x, x2: x, y1: plot.y, y2: plot.y + plot.h, 'class': cls }, g);
        if (lab) ctx.labels.push({ kind: 'v', text: lab, x: x, y1: plot.y, y2: plot.y + plot.h, plot: plot, lane: o.lane, fixed: o.laneFix && o.laneFix['r' + ri] });
      } else if (r.kind === 'slope' && r.through) {
        var u0 = xs.f(r.through[0]), v0 = ys.f(r.through[1]), sl = isNum(r.slope) ? r.slope : 1;
        var ua = xs.lo, ub = xs.hi, va = v0 + sl * (ua - u0), vb = v0 + sl * (ub - u0);
        // clip to the y domain
        if (sl !== 0) {
          if (va < ys.lo) { ua = u0 + (ys.lo - v0) / sl; va = ys.lo; }
          if (va > ys.hi) { ua = u0 + (ys.hi - v0) / sl; va = ys.hi; }
          if (vb > ys.hi) { ub = u0 + (ys.hi - v0) / sl; vb = ys.hi; }
          if (vb < ys.lo) { ub = u0 + (ys.lo - v0) / sl; vb = ys.lo; }
        }
        var x1 = plot.x + xs.mapT(ua), x2 = plot.x + xs.mapT(ub), y1 = plot.y + plot.h - ys.mapT(va), y2 = plot.y + plot.h - ys.mapT(vb);
        svg('line', { x1: x1, x2: x2, y1: y1, y2: y2, 'class': cls }, g);
        if (lab) ctx.labels.push({ kind: 'slope', text: lab, x1: x1, y1: y1, x2: x2, y2: y2, at: r.label_at, plot: plot });
      }
    });
  }
  function drawAnnotations(ctx, g, anns, plot, xs, ys) {
    (anns || []).forEach(function (a) {
      if (!a || !a.text) return;
      var hasX = isNum(a.x) && xs.inDomain(a.x), hasY = isNum(a.y) && ys && ys.inDomain(a.y);
      if (!hasX) return;
      var x = plot.x + xs.map(a.x);
      var y = hasY ? plot.y + plot.h - ys.map(a.y) : plot.y + 12;
      if (hasY) svg('circle', { cx: x, cy: y, r: 2.5, 'class': 'c-annot-dot' }, g);
      else svg('line', { x1: x, x2: x, y1: plot.y, y2: plot.y + plot.h, 'class': 'c-ref' }, g);
      var w = ctx.measure(a.text, 'c-annot');
      var anchor = a.anchor || (x + 6 + w > plot.x + plot.w ? 'end' : 'start');
      var dx = isNum(a.dx) ? a.dx : (anchor === 'end' ? -6 : anchor === 'middle' ? 0 : 6);
      var dy = isNum(a.dy) ? a.dy : (hasY ? (y - plot.y < 20 ? 14 : -6) : 0);
      var tx = x + dx;
      if (anchor === 'start' && tx + w > ctx.width) { anchor = 'end'; tx = x - 6; }
      if (anchor === 'end' && tx - w < 0) { anchor = 'start'; tx = x + 6; }
      ctx.text(g, tx, y + dy, a.text, 'c-annot', anchor);
    });
  }

  // ------------------------------------------------------------------ highlight
  /* spec.highlight: a list of names (series, row or category labels, groups, facets; raw or
     display values), or {series, rows (= categories), groups, facets, range: [lo, hi] (histogram
     bins), label, others}. Matching marks draw at full strength (c-hl), the rest muted (c-muted). */
  function makeHighlight(spec) {
    var h = spec.highlight, all = [], by = {}, range = null, obj = h && typeof h === 'object' && !Array.isArray(h);
    function norm(v) { return (Array.isArray(v) ? v : [v]).filter(function (x) { return x !== null && x !== undefined && x !== ''; }).map(String); }
    if (Array.isArray(h) || typeof h === 'string' || typeof h === 'number') all = norm(h);
    else if (obj) {
      ['series', 'rows', 'groups', 'facets'].forEach(function (k) { if (h[k] !== undefined) by[k] = norm(h[k]); });
      ['categories', 'labels'].forEach(function (k) { if (h[k] !== undefined) by.rows = (by.rows || []).concat(norm(h[k])); });
      if (Array.isArray(h.range) && h.range.length === 2) range = h.range;
    }
    var on = !!(all.length || Object.keys(by).length || range);
    var hl = {
      on: on, range: range, hits: { series: 0, other: 0 },
      label: (obj && h.label) || opts.highlightLabel,
      others: (obj && h.others) || opts.mutedLabel,
      is: function (kind, vals) {
        var list = by[kind] || [];
        return (vals || []).some(function (v) {
          if (v === null || v === undefined) return false;
          var s = String(v);
          return all.indexOf(s) >= 0 || list.indexOf(s) >= 0;
        });
      },
      /* ids: {series: [raw, shown], rows: [...], groups: [...], facets: [...]} */
      match: function (ids) {
        if (!on) return true;
        var hit = false;
        Object.keys(ids).forEach(function (k) {
          if (!hit && ids[k] && hl.is(k, ids[k])) { hit = true; if (k === 'series') hl.hits.series++; else hl.hits.other++; }
        });
        return hit;
      },
      inRange: function (a, b) {
        if (!range) return false;
        var ok = a >= range[0] - 1e-9 && b <= range[1] + 1e-9;
        if (ok) hl.hits.other++;
        return ok;
      },
      cls: function (matched) { return on ? (matched ? ' c-hl' : ' c-muted') : ''; },
      legendCls: function (matched) { return on ? (matched ? ' c-legend-hl' : ' c-legend-muted') : ''; }
    };
    return hl;
  }
  /* display name -> raw values of a series column (a highlight may name either) */
  function rawOf(spec, rows, col) {
    var m = {};
    rows.forEach(function (r) { var d = dispName(spec, r[col]); (m[d] = m[d] || []).push(r[col]); });
    return function (name) { return [name].concat(m[name] || []); };
  }
  /* Legend entries for a highlight of rows, categories, groups or bins (a series highlight
     already shows in the series legend or the direct labels). */
  function highlightLegend(ctx, kind, slot, keyCls) {
    // A legend lists data series only: the styling ("highlighted" / "others") is named by the
    // bold row labels, group headers and callouts, never by a legend entry.
    var hl = null;
    if (!hl || !hl.on || !hl.hits.other) return;
    // with several series the key is neutral ink: full strength against muted, not a series colour
    var k = (keyCls || '') + (slot ? '' : ' c-key-neutral');
    legendItem(ctx, kind, slot, hl.label, k, ' c-legend-hl');
    legendItem(ctx, kind, slot, hl.others, k, ' c-legend-muted');
  }

  // ------------------------------------------------------------------ zones
  /* spec.zones: [{axis: "x" | "y" | "value", from, to, label, style}] -- a shaded range across
     the plot (from/to null = the axis end), drawn behind the marks; "value" is the value axis
     of the chart (x on row charts). The label is placed with the other chart labels. */
  function zoneValues(spec, which) {
    var out = [];
    (spec.zones || []).forEach(function (z) {
      if (!z || (z.axis || 'value') !== which) return;
      [z.from, z.to].forEach(function (v) { if (isNum(v)) out.push(v); });
    });
    return out;
  }
  function drawZones(ctx, g, plot, xs, ys, o) {
    o = o || {};
    (ctx.spec.zones || []).forEach(function (z, i) {
      if (!z) return;
      var ax = z.axis || 'value';
      var alongX = ax === 'x' || (ax === 'value' && o.valueIsX);
      var sc = alongX ? xs : ys;
      if (!sc) return;
      var len = alongX ? plot.w : plot.h;
      function px(v, dflt) { if (v === null || v === undefined) return dflt; var m = sc.map(v); return isNum(m) ? m : dflt; }
      var a = px(z.from, 0), b = px(z.to, len);
      if (a > b) { var t = a; a = b; b = t; }
      if (b < 0 || a > len) return;            // entirely outside the axis
      a = clamp(a, 0, len); b = clamp(b, 0, len);
      var r = alongX ? { x: plot.x + a, y: plot.y, w: Math.max(1, b - a), h: plot.h }
                     : { x: plot.x, y: plot.y + plot.h - b, w: plot.w, h: Math.max(1, b - a) };
      var cls = 'c-zone c-zone-' + (i + 1) + (z.style ? ' c-zone-' + z.style : '');
      svg('rect', { x: r.x, y: r.y, width: r.w, height: r.h, 'class': cls }, g);
      [[z.from, a], [z.to, b]].forEach(function (e) {
        if (!isNum(e[0]) && typeof e[0] !== 'string') return;
        if (e[1] <= 0.5 || e[1] >= len - 0.5) return;
        var p = alongX ? plot.x + e[1] : plot.y + plot.h - e[1];
        if (alongX) svg('line', { x1: p, x2: p, y1: plot.y, y2: plot.y + plot.h, 'class': 'c-zone-edge' }, g);
        else svg('line', { x1: plot.x, x2: plot.x + plot.w, y1: p, y2: p, 'class': 'c-zone-edge' }, g);
      });
      if (z.label) ctx.labels.push({ kind: 'zone', text: z.label, rect: r, alongX: alongX, plot: plot, lane: o.lane, fixed: o.laneFix && o.laneFix['z' + i] });
    });
  }
  /* Row charts: the labels of value lines and zones sit in a lane above the first row, never
     on a row label or a mark. Each label is wrapped to the chart's width and packed into the
     lowest lane row where it is free, beside its line (or inside its zone's edge), so labels
     that share a place stack instead of colliding and none leaves the chart at 400 px.
     Returns {h: lane height, fixed: {key: {lines, x, anchor, row}}} (keys "z<i>", "r<i>"). */
  function laneLayout(ctx, spec, plot, xs) {
    var W = ctx.width, lh = lineH(), items = [], fixed = {};
    (spec.zones || []).forEach(function (z, i) {
      if (!z || !z.label || (z.axis || 'value') === 'y') return;
      function px(v, d) { if (v === null || v === undefined) return d; var m = xs.map(v); return isNum(m) ? m : d; }
      var a = px(z.from, 0), b = px(z.to, plot.w);
      if (a > b) { var t = a; a = b; b = t; }
      if (b < 0 || a > plot.w) return;
      items.push({ key: 'z' + i, text: z.label, cls: 'c-zone-label c-halo', a: plot.x + clamp(a, 0, plot.w), b: plot.x + clamp(b, 0, plot.w), zone: true });
    });
    refList(spec).forEach(function (r, i) {
      if (!r.label || !(r.kind === 'value' || r.kind === 'x') || !xs.inDomain(r.value)) return;
      var x = plot.x + xs.map(r.value);
      items.push({ key: 'r' + i, text: r.label, cls: 'c-ref-label c-halo', a: x, b: x });
    });
    if (!items.length) return { h: 0, fixed: fixed };
    var maxW = Math.max(100, Math.min(W - 8, 320)), rowsUsed = [], nRows = 0;
    function free(r, x0, x1) { return !(rowsUsed[r] || []).some(function (iv) { return x0 < iv[1] && iv[0] < x1; }); }
    items.forEach(function (it) {
      var lines = wrapText(ctx, it.text, maxW, it.cls), w = 0;
      lines.forEach(function (l) { w = Math.max(w, ctx.measure(l, it.cls)); });
      var cands = (it.zone ? [[it.a + 4, 'start'], [it.b - 4, 'end']] : [[it.a + 4, 'start'], [it.a - 4, 'end']])
        .map(function (c) { return { x: c[0], anchor: c[1], bx: c[1] === 'end' ? c[0] - w : c[0] }; })
        .filter(function (c) { return c.bx >= 0 && c.bx + w <= W; });
      // wider than either side of its line: keep it inside the chart, as near its line as it fits
      if (!cands.length) { var bx = clamp(it.a + 4, 0, Math.max(0, W - w - 1)); cands = [{ x: bx, anchor: 'start', bx: bx }]; }
      var best = null;
      cands.forEach(function (c) {
        for (var r = 0; r < 40; r++) {
          var ok = true;
          for (var k = 0; k < lines.length && ok; k++) ok = free(r + k, c.bx - 8, c.bx + w + 8);
          if (ok) { if (!best || r < best.row) best = { x: c.x, anchor: c.anchor, bx: c.bx, row: r }; break; }
        }
      });
      if (!best) return;
      for (var k = 0; k < lines.length; k++) (rowsUsed[best.row + k] = rowsUsed[best.row + k] || []).push([best.bx, best.bx + w]);
      nRows = Math.max(nRows, best.row + lines.length);
      fixed[it.key] = { lines: lines, x: best.x, anchor: best.anchor, bx: best.bx, w: w, row: best.row };
    });
    var h = nRows * lh + 6;
    // baselines: row 0 is the lane row nearest the marks
    Object.keys(fixed).forEach(function (k) {
      var f = fixed[k], n = f.lines.length;
      f.ys = f.lines.map(function (l, j) { return plot.y + h - 6 - (f.row + (n - 1 - j)) * lh; });
    });
    return { h: nRows ? h : 0, fixed: fixed };
  }

  // ------------------------------------------------------------------ label placement
  /* Reference-line, zone and callout labels are placed after the marks are drawn. Each label
     tries candidate positions in order of preference and takes the one that covers the least:
     texts and dots/bars by area, lines by the length that crosses the label, leaving the svg
     or the plot costs most. Placed labels become obstacles for the next one. */
  function pathPoints(d) {
    var out = [], cur = null, x = 0, y = 0, m, re = /([MLHVQZmlhvz])([^MLHVQZmlhvz]*)/g;
    function num(s) { return (s.match(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi) || []).map(Number); }
    while ((m = re.exec(d || ''))) {
      var c = m[1], n = num(m[2]), i;
      if (c === 'M' || c === 'm') {
        for (i = 0; i + 1 < n.length; i += 2) {
          x = c === 'm' ? x + n[i] : n[i]; y = c === 'm' ? y + n[i + 1] : n[i + 1];
          if (i === 0) { cur = [[x, y]]; out.push(cur); } else cur.push([x, y]);
        }
        continue;
      }
      if (!cur) continue;
      if (c === 'L' || c === 'l') for (i = 0; i + 1 < n.length; i += 2) { x = c === 'l' ? x + n[i] : n[i]; y = c === 'l' ? y + n[i + 1] : n[i + 1]; cur.push([x, y]); }
      else if (c === 'H') n.forEach(function (v) { x = v; cur.push([x, y]); });
      else if (c === 'V') n.forEach(function (v) { y = v; cur.push([x, y]); });
      else if (c === 'h') n.forEach(function (v) { x += v; cur.push([x, y]); });
      else if (c === 'v') n.forEach(function (v) { y += v; cur.push([x, y]); });
      else if (c === 'Q') for (i = 0; i + 3 < n.length; i += 4) { x = n[i + 2]; y = n[i + 3]; cur.push([x, y]); }
      else if (c === 'Z' || c === 'z') { if (cur.length) cur.push(cur[0].slice()); }
    }
    return out;
  }
  function boxOverlap(a, b) {
    var w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x), hh = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
    return w > 0 && hh > 0 ? w * hh : 0;
  }
  /* length of segment s = [x1, y1, x2, y2] inside box b (Liang-Barsky) */
  function clipLen(s, b) {
    if (Math.max(s[0], s[2]) < b.x || Math.min(s[0], s[2]) > b.x + b.w || Math.max(s[1], s[3]) < b.y || Math.min(s[1], s[3]) > b.y + b.h) return 0;
    var x0 = s[0], y0 = s[1], dx = s[2] - x0, dy = s[3] - y0, t0 = 0, t1 = 1;
    var p = [-dx, dx, -dy, dy], q = [x0 - b.x, b.x + b.w - x0, y0 - b.y, b.y + b.h - y0];
    for (var i = 0; i < 4; i++) {
      if (p[i] === 0) { if (q[i] < 0) return 0; continue; }
      var r = q[i] / p[i];
      if (p[i] < 0) { if (r > t1) return 0; if (r > t0) t0 = r; } else { if (r < t0) return 0; if (r < t1) t1 = r; }
    }
    var len = Math.hypot(dx, dy) * (t1 - t0);
    return len > 0 ? len : (dx === 0 && dy === 0 ? 1 : 0);
  }
  function inPoly(pt, poly) {
    var inside = false;
    for (var i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      var a = poly[i], b = poly[j];
      if ((a[1] > pt[1]) !== (b[1] > pt[1]) && pt[0] < (b[0] - a[0]) * (pt[1] - a[1]) / (b[1] - a[1] || 1e-9) + a[0]) inside = !inside;
    }
    return inside;
  }
  function obstacleSet(ctx) {
    var s = ctx.svg, sr = s.getBoundingClientRect(), k = sr.width ? ctx.width / sr.width : 1;
    var obs = { boxes: [], segs: [], polys: [], groupTops: [] };
    Array.prototype.forEach.call(s.querySelectorAll('text'), function (t) {
      if (t === ctx.measurer || t.closest('.c-hover')) return;
      var r = t.getBoundingClientRect();
      if (r.height > 0 && /\bc-group-label\b/.test(t.getAttribute('class') || '')) obs.groupTops.push((r.top - sr.top) * k);
      if (r.width > 0 && r.height > 0) obs.boxes.push({ b: { x: (r.left - sr.left) * k, y: (r.top - sr.top) * k, w: r.width * k, h: r.height * k }, w: 4 });
    });
    var sel = '.c-marks path, .c-marks line, .c-marks circle, .c-marks rect, .c-marks polygon, .c-mark, line.c-ref, line.c-zone-edge, line.c-group-rule, .c-direct-labels line, .c-annot-dot';
    Array.prototype.forEach.call(s.querySelectorAll(sel), function (el) {
      if (el.closest('.c-hover')) return;
      var tag = el.tagName.toLowerCase(), cls = el.getAttribute('class') || '';
      var muted = !!el.closest('.c-muted'), w = /\bc-group-rule\b/.test(cls) ? 2.5 : muted ? 0.6 : (/\bc-(ref|zone-edge)\b/.test(cls) ? 0.8 : 3);
      if (tag === 'line') {
        obs.segs.push({ s: [+el.getAttribute('x1'), +el.getAttribute('y1'), +el.getAttribute('x2'), +el.getAttribute('y2')], w: w, rule: /\bc-group-rule\b/.test(cls), mark: !/\bc-(ref|group-rule|zone-edge)\b/.test(cls) && !!el.closest('.c-marks'), href: /\bc-(ref|zone-edge)\b/.test(cls) && Math.abs(+el.getAttribute('y1') - +el.getAttribute('y2')) < 1 });
        return;
      }
      if (tag === 'path' && /\bc-(band|area)\b/.test(cls)) {
        pathPoints(el.getAttribute('d')).forEach(function (pl) { if (pl.length > 2) obs.polys.push(pl); });
        return;
      }
      if (tag === 'path' && /\bc-(line|aux-line|ref)\b/.test(cls)) {
        pathPoints(el.getAttribute('d')).forEach(function (pl) {
          var isLine = /\bc-line\b/.test(cls) && !/\bc-(aux-line|expected)\b/.test(cls) && !muted;
          for (var i = 1; i < pl.length; i++) obs.segs.push({ s: [pl[i - 1][0], pl[i - 1][1], pl[i][0], pl[i][1]], w: w, mark: isLine });
        });
        return;
      }
      var bb;
      try { bb = el.getBBox(); } catch (e) { return; }
      if (bb.width > 0 || bb.height > 0) obs.boxes.push({ b: { x: bb.x, y: bb.y, w: Math.max(bb.width, 1), h: Math.max(bb.height, 1) }, w: muted ? 0.8 : 2.5, mark: bb.width <= 30 && bb.height <= 30 });
    });
    return obs;
  }
  function scoreBox(ctx, obs, b, o) {
    var s = 0, W = ctx.width, pad = 2;
    var bp = { x: b.x - pad, y: b.y - pad, w: b.w + 2 * pad, h: b.h + 2 * pad };
    if (b.x < 0) s += 1e5 - b.x * 1e3;
    if (b.x + b.w > W) s += 1e5 + (b.x + b.w - W) * 1e3;
    if (b.y < 0) s += 1e5 - b.y * 1e3;
    var P = o.bounds;
    if (P) s += (b.w * b.h - boxOverlap(b, P)) * (isNum(o.outside) ? o.outside : 3);
    obs.boxes.forEach(function (ob) { var a = boxOverlap(bp, ob.b); if (a > 0) s += a * ob.w + 40 * ob.w; });
    obs.segs.forEach(function (sg) { var l = clipLen(sg.s, bp); if (l > 0) s += l * 6 * sg.w + 20 * sg.w; });
    if (obs.polys.length) {
      var pts = [[b.x, b.y], [b.x + b.w, b.y], [b.x, b.y + b.h], [b.x + b.w, b.y + b.h], [b.x + b.w / 2, b.y + b.h / 2]];
      obs.polys.forEach(function (pg) { pts.forEach(function (p) { if (inPoly(p, pg)) s += 12; }); });
    }
    return s;
  }
  /* box of a one-line label whose anchor point (text-anchor, baseline) is (x, y) */
  function labelBox(x, y, w, anchor) {
    var fs = opts.fontSize;
    return { x: anchor === 'end' ? x - w : anchor === 'middle' ? x - w / 2 : x, y: y - fs * 0.8, w: w, h: fs * 1.05 };
  }
  function pickBest(ctx, obs, cands, o) {
    var best = null, bs = Infinity;
    cands.forEach(function (c, i) {
      var sc = scoreBox(ctx, obs, c.box, o) + i * (o.orderCost || 6) + (c.extra || 0);
      if (sc < bs) { bs = sc; best = c; }
    });
    return best;
  }
  function placeLineLabel(ctx, obs, layer, rq) {
    var cls = rq.kind === 'zone' ? 'c-zone-label c-halo' : 'c-ref-label c-halo';
    var fs = opts.fontSize, lh = lineH(), w = ctx.measure(rq.text, cls), P = rq.plot, cands = [];
    if (rq.fixed) {   // a row chart's lane: the place was reserved at layout (laneLayout)
      var fx = rq.fixed;
      fx.lines.forEach(function (l, j) { ctx.text(layer, fx.x, fx.ys[j], l, cls, fx.anchor); });
      obs.boxes.push({ b: { x: fx.bx, y: fx.ys[0] - fs * 0.8, w: fx.w, h: fx.ys[fx.ys.length - 1] - fx.ys[0] + fs * 1.05 }, w: 4 });
      return;
    }
    function add(x, y, anchor, extra) {
      // a label never leaves the chart's width: slide it back inside along its line
      var b = labelBox(x, y, w, anchor), over = b.x + w - (ctx.width - 1);
      if (over > 0) { x -= over; b.x -= over; }
      if (b.x < 1) { x += 1 - b.x; b.x = 1; }
      cands.push({ x: x, y: y, anchor: anchor, box: b, extra: extra || 0 });
    }
    if (rq.kind === 'h') {
      var xa = rq.x1, xb = rq.x2, y = rq.y;
      [[xb - 2, 'end'], [xa + 4, 'start'], [(xa + xb) / 2, 'middle'], [xa + (xb - xa) * 0.75, 'middle'], [xa + (xb - xa) * 0.25, 'middle']].forEach(function (p) {
        add(p[0], y - 4, p[1]); add(p[0], y + fs + 1, p[1]);
      });
    } else if (rq.kind === 'v') {
      var x = rq.x;
      if (isNum(rq.lane)) { add(x + 4, rq.lane, 'start'); add(x - 4, rq.lane, 'end'); }
      [P.y + 12, P.y + 12 + lh, P.y + 12 + 2 * lh, P.y + P.h * 0.5, P.y + P.h - 6, P.y + P.h * 0.3, P.y + P.h * 0.7].forEach(function (yy) {
        add(x + 4, yy, 'start'); add(x - 4, yy, 'end');
      });
    } else if (rq.kind === 'slope') {
      var ang = Math.atan2(rq.y2 - rq.y1, rq.x2 - rq.x1), ca = Math.cos(ang), sa = Math.sin(ang);
      var frs = [isNum(rq.at) ? rq.at : 0.55, 0.4, 0.7, 0.25, 0.85, 0.12];
      // a narrow chart has no room for text along the line: set it level, beside the line
      if (ctx.width < 560) frs.forEach(function (fr) {
        var tx = rq.x1 + (rq.x2 - rq.x1) * fr, ty = rq.y1 + (rq.y2 - rq.y1) * fr, up = rq.y2 < rq.y1;
        add(tx - 6, ty - 8, up ? 'end' : 'start'); add(tx + 6, ty + fs + 6, up ? 'start' : 'end');
        add(tx, ty - 14, 'middle', 4); add(tx, ty + fs + 12, 'middle', 4);
      });
      else frs.forEach(function (fr) {
        [fs + 2, -4].forEach(function (dy) {
          var tx = rq.x1 + (rq.x2 - rq.x1) * fr, ty = rq.y1 + (rq.y2 - rq.y1) * fr;
          var cs = [[0, dy - fs * 0.8], [w, dy - fs * 0.8], [0, dy + fs * 0.25], [w, dy + fs * 0.25]].map(function (p) {
            return [tx + p[0] * ca - p[1] * sa, ty + p[0] * sa + p[1] * ca];
          });
          var xs_ = cs.map(function (p) { return p[0]; }), ys_ = cs.map(function (p) { return p[1]; });
          var bx = Math.min.apply(null, xs_), by = Math.min.apply(null, ys_);
          // a rotated box's bounding box overstates its area: score a strip along the line instead
          cands.push({ x: tx, y: ty + dy, anchor: 'start', rot: ang * 180 / Math.PI, rx: tx, ry: ty, box: { x: bx, y: by, w: Math.max.apply(null, xs_) - bx, h: Math.max.apply(null, ys_) - by } });
        });
      });
    } else if (rq.kind === 'zone') {
      var r = rq.rect;
      if (rq.alongX) {
        if (isNum(rq.lane)) { add(r.x + 4, rq.lane, 'start'); add(r.x + r.w - 4, rq.lane, 'end'); add(r.x + r.w / 2, rq.lane, 'middle'); }
        add(r.x + 4, r.y + fs + 2, 'start'); add(r.x + r.w - 4, r.y + fs + 2, 'end');
        add(r.x + 4, r.y + r.h - 5, 'start'); add(r.x + r.w - 4, r.y + r.h - 5, 'end');
        add(r.x + r.w / 2, r.y + fs + 2, 'middle'); add(r.x + r.w / 2, r.y + r.h / 2, 'middle');
        add(r.x + r.w + 4, r.y + fs + 2, 'start', 20); add(r.x - 4, r.y + fs + 2, 'end', 20);
      } else {
        var inside = r.h >= fs + 4;
        if (inside) {
          add(r.x + 4, r.y + fs + 2, 'start'); add(r.x + r.w - 4, r.y + fs + 2, 'end');
          add(r.x + 4, r.y + r.h - 5, 'start'); add(r.x + r.w - 4, r.y + r.h - 5, 'end');
        }
        add(r.x + 4, r.y - 4, 'start', 15); add(r.x + r.w - 4, r.y - 4, 'end', 15);
        add(r.x + 4, r.y + r.h + fs + 1, 'start', 15); add(r.x + r.w - 4, r.y + r.h + fs + 1, 'end', 15);
        add(r.x + r.w / 2, r.y + Math.min(r.h, fs + 2), 'middle', 10);
      }
    }
    var best = pickBest(ctx, obs, cands, { bounds: P });
    if (!best) return;
    var t = ctx.text(layer, best.x, best.y, rq.text, cls, best.anchor);
    if (best.rot !== undefined) t.setAttribute('transform', 'rotate(' + best.rot.toFixed(1) + ' ' + best.rx.toFixed(1) + ' ' + best.ry.toFixed(1) + ')');
    obs.boxes.push({ b: best.box, w: 4 });
  }
  /* A callout: wrapped text with a short leader to its target ({x, y} in px, or {x, rule} for
     a position on the x axis only). */
  var DIRS = { e: [1, 0], ne: [0.75, -0.75], se: [0.75, 0.75], n: [0, -1], s: [0, 1], nw: [-0.75, -0.75], w: [-1, 0], sw: [-0.75, 0.75] };
  function placeCallout(ctx, obs, layer, c, t) {
    var cls = 'c-callout c-halo', lh = lineH(), fs = opts.fontSize, W = ctx.width;
    var maxW = Math.max(80, Math.min(isNum(c.width) ? c.width : opts.calloutWidth, W * 0.46));
    var P = t.plot || ctx.plotBounds;
    var g = svg('g', { 'class': 'c-callout-g' }, layer);
    var ty = t.y;
    if (t.rule) {
      svg('line', { x1: t.x, x2: t.x, y1: P.y, y2: P.y + P.h, 'class': 'c-callout-rule' }, g);
      ty = P.y + 6;
    }
    var order = (c.side ? [String(c.side).toLowerCase()] : []).concat(t.rule ? ['e', 'w', 'se', 'sw'] : ['ne', 'e', 'se', 'nw', 'w', 'sw', 'n', 's']);
    order = uniq(order).filter(function (k) { return DIRS[k]; });
    // two wrap widths: the full one, and a narrower block (one more line) for tight corners
    var shapes = [], seen = {};
    [maxW, Math.max(70, maxW * 0.62)].forEach(function (mw, si) {
      var lines = wrapText(ctx, c.text, mw, cls);
      if (!lines.length || seen[lines.join('\n')]) return;
      seen[lines.join('\n')] = 1;
      var w = 0;
      lines.forEach(function (l) { w = Math.max(w, ctx.measure(l, cls)); });
      shapes.push({ lines: lines, w: w, h: (lines.length - 1) * lh + fs * 1.05, cost: si * 60 });
    });
    if (!shapes.length) return;
    var cands = [];
    function boxAt(sh, px, py, ux, uy) {
      var bx = ux > 0.1 ? px : ux < -0.1 ? px - sh.w : px - sh.w / 2;
      var by = uy > 0.1 ? py : uy < -0.1 ? py - sh.h : py - sh.h / 2;
      bx = clamp(bx, 2, Math.max(2, W - sh.w - 2));            // stay inside the chart's width
      return { x: bx, y: by, w: sh.w, h: sh.h };
    }
    shapes.forEach(function (sh) {
      if (isNum(c.dx) || isNum(c.dy)) {
        var dx = isNum(c.dx) ? c.dx : 0, dy = isNum(c.dy) ? c.dy : 0;
        cands.push({ box: boxAt(sh, t.x + dx, ty + dy, dx, dy), sh: sh, extra: -400 + sh.cost });
      }
      (t.rule ? [6, 16, 30, 60] : [10, 18, 30, 46, 68, 96, 130, 170]).forEach(function (d, di) {
        order.forEach(function (k) {
          var u = DIRS[k];
          var bx = boxAt(sh, t.x + u[0] * d, ty + u[1] * d, u[0], u[1]);
          // a leader that crosses other text costs as much as covering it
          var lx = clamp(t.x, bx.x, bx.x + bx.w), ly = clamp(ty, bx.y, bx.y + bx.h), cross = 0;
          if (d > 20) obs.boxes.forEach(function (ob) { if (ob.w >= 4 && clipLen([t.x, ty, lx, ly], ob.b) > 0) cross += 250; });
          cands.push({ box: bx, sh: sh, extra: di * 12 + cross + sh.cost });
        });
      });
    });
    // the target itself must stay visible
    obs.boxes.push({ b: { x: t.x - 5, y: ty - 5, w: 10, h: 10 }, w: 8 });
    var po = { bounds: P, outside: 0.25, orderCost: 1 };
    var best = pickBest(ctx, obs, cands, po);
    // No free place near the target (a narrow or crowded chart): scan the whole chart for the
    // nearest place that covers nothing, with a third, narrower wrap; the leader gets longer.
    var scanned = null;
    function scanAll() {
      if (scanned) return scanned;
      var l3 = wrapText(ctx, c.text, Math.max(64, maxW * 0.45), cls), k3 = l3.join('\n');
      if (l3.length && !seen[k3]) {
        var w3 = 0; l3.forEach(function (l) { w3 = Math.max(w3, ctx.measure(l, cls)); });
        shapes.push({ lines: l3, w: w3, h: (l3.length - 1) * lh + fs * 1.05, cost: 90 });
      }
      var Hh = ctx.height || (P.y + P.h), scan = [];
      shapes.forEach(function (sh) {
        for (var yy = 2; yy <= Hh - sh.h - 2; yy += 6) for (var xx = 2; xx <= W - sh.w - 2; xx += 12) {
          var bx = { x: xx, y: yy, w: sh.w, h: sh.h };
          var lx = clamp(t.x, bx.x, bx.x + bx.w), ly = clamp(ty, bx.y, bx.y + bx.h), dd = Math.hypot(lx - t.x, ly - ty);
          if (dd < 8) continue;
          var cross = 0;
          obs.boxes.forEach(function (ob) { if (ob.w >= 4 && clipLen([t.x, ty, lx, ly], ob.b) > 0) cross += 250; });
          scan.push({ box: bx, sh: sh, extra: 25 + dd * 0.45 + cross + sh.cost });
        }
      });
      scanned = scan;
      return scan;
    }
    if (best && scoreBox(ctx, obs, best.box, po) > 30) {
      var b2 = pickBest(ctx, obs, scanAll(), { bounds: P, outside: 0.25, orderCost: 0 });
      if (b2 && scoreBox(ctx, obs, b2.box, po) + b2.extra < scoreBox(ctx, obs, best.box, po) + (best.extra || 0)) best = b2;
    }
    /* A callout may never cover other text (a row label, a group header, a value, another
       callout), cross a group's rule with its text or its leader, or sit in a group other than
       its target's. When the best place breaks that, the best place that keeps it is taken;
       when there is none, the callout becomes a numbered note under the chart, with its number
       at the mark. */
    var tops = obs.groupTops.slice().sort(function (a, b2) { return a - b2; }), bandTop = -Infinity, bandBot = Infinity;
    tops.forEach(function (y) { if (y <= ty + 1) bandTop = y; });
    for (var bi = 0; bi < tops.length; bi++) if (tops[bi] > ty + 1) { bandBot = tops[bi]; break; }
    var nObs = obs.boxes.length - 1;
    function legal(bx) {
      if (bx.y < bandTop - 1 || bx.y + bx.h > bandBot + 1) return false;
      if (bx.y < P.y - 2 || bx.y + bx.h > P.y + P.h + 2) return false;   // inside the plot's height

      var pad = { x: bx.x - 2, y: bx.y - 1, w: bx.w + 4, h: bx.h + 2 };
      for (var oi = 0; oi < nObs; oi++) { var ob = obs.boxes[oi]; if ((ob.w >= 4 || ob.mark) && boxOverlap(pad, ob.b) > 0) return false; }
      var lx = clamp(t.x, bx.x, bx.x + bx.w), ly = clamp(ty, bx.y, bx.y + bx.h);
      for (var si = 0; si < obs.segs.length; si++) {
        var sg = obs.segs[si];
        if ((sg.mark || sg.href) && clipLen(sg.s, pad) > 0) return false;
        if (!sg.rule) continue;
        if (clipLen(sg.s, pad) > 0) return false;
        var ry = sg.s[1], x1 = Math.min(sg.s[0], sg.s[2]), x2 = Math.max(sg.s[0], sg.s[2]);
        if (ry > Math.min(ty, ly) && ry < Math.max(ty, ly)) {
          var xa = t.x + (lx - t.x) * (ry - ty) / ((ly - ty) || 1e-9);
          if (xa >= x1 && xa <= x2) return false;
        }
      }
      for (var ok2 = 0; ok2 < nObs; ok2++) { var od = obs.boxes[ok2]; if (od.w >= 4 && clipLen([t.x, ty, lx, ly], od.b) > 2) return false; }
      return true;
    }
    var asNote = false;
    if (best && !t.rule && !legal(best.box)) {
      var pool = cands.filter(function (cd) { return legal(cd.box); });
      if (!pool.length) pool = scanAll().filter(function (cd) { return legal(cd.box); });
      if (pool.length) best = pickBest(ctx, obs, pool, { bounds: P, outside: 0.25, orderCost: 0 });
      else asNote = true;
    }
    if (asNote) {
      obs.boxes.pop();
      var n = ctx.noteN = (ctx.noteN || 0) + 1, Hn = ctx.height || (P.y + P.h);
      // the number at the mark: the free corner nearest to it
      var nw = ctx.measure(String(n), cls + ' c-callout-num') + 2, nc = [];
      [[7, -7], [-7, -7], [7, 9], [-7, 9], [10, 1], [-10, 1], [0, -11], [0, 13]].forEach(function (o2) {
        var cx = t.x + o2[0], cy = ty + o2[1];
        nc.push({ box: { x: clamp(o2[0] > 0 ? cx : o2[0] < 0 ? cx - nw : cx - nw / 2, 1, W - nw - 1), y: cy - fs * 0.5, w: nw, h: fs }, extra: 0 });
      });
      var nb = pickBest(ctx, obs, nc, { bounds: P, outside: 0.25, orderCost: 2 }).box;
      if (!t.rule) svg('circle', { cx: t.x, cy: ty, r: 5, 'class': 'c-callout-ring' }, g);
      ctx.text(g, nb.x + nb.w / 2, nb.y + fs * 0.85, String(n), cls + ' c-callout-num', 'middle');
      obs.boxes.push({ b: nb, w: 4 });
      var nl = wrapText(ctx, c.text, Math.max(80, W - 26), cls + ' c-callout-note');
      var y0 = Math.max(Hn, ctx.noteY || 0) + (ctx.noteY ? 2 : 8);
      ctx.text(g, 2, y0 + fs * 0.8, String(n), cls + ' c-callout-num', 'start');
      nl.forEach(function (l, i2) { ctx.text(g, 20, y0 + fs * 0.8 + i2 * lh, l, cls + ' c-callout-note', 'start'); });
      ctx.noteY = y0 + (nl.length - 1) * lh + fs * 1.05;
      resizeSvg(ctx, ctx.noteY + 6); ctx.height = Math.max(Hn, ctx.noteY + 6);
      return;
    }
    obs.boxes.pop();
    if (!best) return;
    var b = best.box, sh = best.sh;
    // leader: from the target to the nearest point of the text block
    var nx = clamp(t.x, b.x - 3, b.x + b.w + 3), ny = clamp(ty, b.y - 2, b.y + b.h + 2), dist = Math.hypot(nx - t.x, ny - ty);
    var ring = !t.rule && c.ring !== undefined ? c.ring !== false : !t.rule && t.ring !== false;
    if (ring) svg('circle', { cx: t.x, cy: ty, r: 5, 'class': 'c-callout-ring' }, g);
    if (dist > 9) {
      var gap = ring ? 6 : 3, f = gap / dist;
      svg('line', { x1: t.x + (nx - t.x) * f, y1: ty + (ny - ty) * f, x2: nx, y2: ny, 'class': 'c-callout-leader' }, g);
    }
    var anchor = b.x >= t.x - 1 ? 'start' : b.x + b.w <= t.x + 1 ? 'end' : 'middle';
    var tx = anchor === 'start' ? b.x : anchor === 'end' ? b.x + b.w : b.x + b.w / 2;
    sh.lines.forEach(function (l, i) { ctx.text(g, tx, b.y + fs * 0.8 + i * lh, l, cls, anchor); });
    obs.boxes.push({ b: b, w: 4 });
  }
  function placeLabels(ctx) {
    var reqs = ctx.labels || [];
    var calls = (ctx.spec.callouts || []).filter(function (c) { return c && c.text; });
    if (!reqs.length && !calls.length) return;
    var obs = obstacleSet(ctx);
    var layer = svg('g', { 'class': 'c-labels' });
    if (ctx.hoverLayer && ctx.hoverLayer.parentNode === ctx.svg) ctx.svg.insertBefore(layer, ctx.hoverLayer);
    else ctx.svg.appendChild(layer);
    reqs.forEach(function (rq) { placeLineLabel(ctx, obs, layer, rq); });
    var missed = [];
    calls.forEach(function (c, i) {
      var t = ctx.locate ? ctx.locate(c) : null;
      if (!t || !isNum(t.x) || (!t.rule && !isNum(t.y))) { missed.push(i + 1); return; }
      placeCallout(ctx, obs, layer, c, t);
    });
    if (missed.length) {
      ctx.box.setAttribute('data-unplaced-callouts', missed.join(' '));
      if (window.console && console.warn) console.warn('LabCharts: figure ' + ctx.id + ': callout(s) ' + missed.join(', ') + ' match no mark');
    }
  }

  // ------------------------------------------------------------------ XY frame for numeric charts
  function xyLayout(ctx, xs0, ys0, o) {
    // compute margins from tick label widths; returns plot rect and final scales
    var spec = ctx.spec, W = ctx.width;
    var xTitle = axisTitle(spec.x), yTitle = axisTitle(spec.y);
    var xNote = axisNote(spec.x), yLines = yTitleLines(ctx, spec.y, o.plotH);
    var plotH = o.plotH;
    var ys = makeScale(spec.y, o.yValues, plotH, { zero: o.zeroY, horizontal: false, integer: o.yInteger });
    var left = yTickWidth(ctx, ys) + Math.max(opts.ticks === 'out' ? opts.tickLength : 0, 0) + 8 + (opts.frame === 'range' ? 4 : 0);
    left += sideTitleW(yLines);
    var right = o.right || 8;
    var plot = { x: left, y: (o.top !== undefined ? o.top : (yLines.length && opts.yTitle !== 'side' ? topPad(yLines.length) : 10)), w: Math.max(60, W - left - right), h: plotH };
    var xs = makeScale(spec.x, o.xValues, plot.w, { zero: o.zeroX, horizontal: true, exact: o.xExact, pad: o.xPad, labels: spec.labels });
    var xLines = titleLines(ctx, xTitle, xNote, W - 4).length;
    return { plot: plot, xs: xs, ys: ys, xTitle: xTitle, yTitle: yTitle, xNote: xNote, yLines: yLines, xLines: xLines };
  }
  function plotHeight(ctx, w) {
    var spec = ctx.spec;
    if (isNum(spec.height)) return spec.height;
    return clamp(Math.round(w * (isNum(spec.aspect) ? spec.aspect : opts.aspect)), opts.minPlotHeight, opts.maxPlotHeight);
  }

  // ================================================================== renderers
  var R = {};

  // ------------------------------------------------------------------ timeseries_band
  R.timeseries_band = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var xc = rc.x, oc = rc.observed, ec = rc.expected, loc = rc.lo, hic = rc.hi, ac = rc.aux, fc = rc.facet;
    var facets = fc ? uniq(rows.map(function (r) { return r[fc]; })) : [null];
    var W = ctx.width;
    var cols = fc ? clamp(Math.floor(W / 300), 1, Math.min(3, facets.length)) : 1;
    var gap = 22;
    var panelW = (W - gap * (cols - 1)) / cols;
    var auxH = ac ? clamp(Math.round(panelW * 0.13), 46, 70) : 0;
    var yv = [], xv = [];
    rows.forEach(function (r) { xv.push(r[xc]); [oc, ec, loc, hic].forEach(function (c) { if (c) yv.push(r[c]); }); });
    (spec.annotations || []).forEach(function (a) { if (isNum(a.y)) yv.push(a.y); });
    refList(spec).forEach(function (r) { if (r.kind === 'y' && isNum(r.value)) yv.push(r.value); });
    yv = yv.concat(zoneValues(spec, 'y'));
    var plotH = fc ? clamp(Math.round(panelW * 0.5), 130, 220) : plotHeight(ctx, W);
    // scales (shared across facets)
    var ys = makeScale(spec.y, yv, plotH, { zero: false });
    var yLines = yTitleLines(ctx, spec.y, plotH);
    var leftW = yTickWidth(ctx, ys) + Math.max(opts.ticks === 'out' ? opts.tickLength : 0, 0) + 8 + (opts.frame === 'range' ? 4 : 0) + sideTitleW(yLines);
    var rightW = 10;
    var xTitle = axisTitle(spec.x), xNote = axisNote(spec.x);
    var xLines = titleLines(ctx, xTitle, xNote, W - 4).length;
    var titleTop = (yLines.length && opts.yTitle !== 'side') ? topPad(yLines.length) : 8;
    var facetTitle = fc ? opts.fontSize + 10 : 0;
    // the aux panel's title wraps to the panel's width (never cut); its extra lines add height
    var auxLab = ac ? ((spec.aux_axis && spec.aux_axis.label) || dispName(spec, ac)) : '';
    var auxLines = ac ? wrapText(ctx, auxLab, Math.max(60, panelW - leftW - rightW - 8), 'c-aux-title') : [];
    var auxExtra = Math.max(0, auxLines.length - 1) * lineH();
    var auxBlock = ac ? auxH + 30 + auxExtra : 0;
    var panelTotalH = facetTitle + titleTop + plotH + auxBlock + bottomPad(xLines);
    var rowsN = Math.ceil(facets.length / cols);
    var totalH = rowsN * panelTotalH + (rowsN - 1) * 16;
    resizeSvg(ctx, totalH);
    ctx.height = totalH;
    var xs = makeScale(spec.x, xv.concat(zoneValues(spec, 'x')), panelW - leftW - rightW, { horizontal: true, exact: true, labels: spec.labels });
    // legend
    legendItem(ctx, 'step', null, spec.observed_label || 'Observed', 'c-observed');
    if (ec) legendItem(ctx, 'line', null, spec.expected_label || 'Expected', 'c-expected');
    if (loc && hic) legendItem(ctx, 'band', null, spec.band_label || 'Band', 'c-band-key');
    var focusItems = [];
    var panels = [];
    facets.forEach(function (fv, fi) {
      var col = fi % cols, row = Math.floor(fi / cols);
      var ox = col * (panelW + gap), oy = row * (panelTotalH + 16);
      var fhl = fc ? hl.match({ facets: [fv, dispName(spec, fv)] }) : true;
      var g = svg('g', { 'class': 'c-panel' + (fc ? hl.cls(fhl) : '') }, ctx.svg);
      var prows = fc ? rows.filter(function (r) { return r[fc] === fv; }) : rows;
      prows = prows.filter(function (r) { return isNum(r[xc]); }).sort(function (a, b) { return a[xc] - b[xc]; });
      if (fc) ctx.text(g, ox, oy + opts.fontSize, dispName(spec, fv), 'c-facet-title', 'start');
      var plot = { x: ox + leftW, y: oy + facetTitle + titleTop, w: panelW - leftW - rightW, h: plotH };
      var gm = gridMode();
      plotFrame(ctx, g, plot);
      drawYAxis(ctx, g, ys, plot, { grid: gm !== 'none', lines: (fc && col > 0) ? [] : yLines, titleX: ox, dataExtent: extent(yv) });
      drawXAxis(ctx, g, xs, plot, { grid: gm === 'both', title: ac ? '' : xTitle, note: ac ? '' : xNote, dataExtent: extent(xv), noLabels: !!ac });
      drawZones(ctx, g, plot, xs, ys, {});
      var clip = clipRect(ctx, plot);
      var marks = svg('g', { 'class': 'c-marks', 'clip-path': clip }, g);
      function P(r, c) { return [plot.x + xs.map(r[xc]), plot.y + plot.h - ys.map(r[c])]; }
      if (loc && hic) {
        var top = prows.filter(function (r) { return isNum(r[hic]); }).map(function (r) { return P(r, hic); });
        var bot = prows.filter(function (r) { return isNum(r[loc]); }).map(function (r) { return P(r, loc); });
        svg('path', { d: areaPath(top, bot), 'class': 'c-band c-mark' }, marks);
      }
      if (ec) svg('path', { d: linePath(prows.map(function (r) { return isNum(r[ec]) ? P(r, ec) : null; }), false), 'class': 'c-line c-expected c-mark' }, marks);
      var step = spec.observed_style === 'step' || (opts.observedStep && spec.observed_style !== 'line' && prows.length >= 200);
      svg('path', { d: linePath(prows.map(function (r) { return isNum(r[oc]) ? P(r, oc) : null; }), step), 'class': 'c-line c-observed c-mark' }, marks);
      var ann = svg('g', { 'class': 'c-annotations' }, g);
      drawRefs(ctx, ann, refList(spec), plot, xs, ys, {});
      drawAnnotations(ctx, ann, spec.annotations, plot, xs, ys);
      // aux panel
      var auxPlot = null, auxScale = null;
      if (ac) {
        auxPlot = { x: plot.x, y: plot.y + plot.h + 26 + auxExtra, w: plot.w, h: auxH };
        var av = prows.map(function (r) { return r[ac]; });
        auxScale = makeScale(spec.aux_axis || { scale: 'linear' }, av, auxH, { zero: true });
        auxScale.ticks = auxScale.ticks.filter(function (t, i, a) { return i === 0 || i === a.length - 1; });
        var ga = svg('g', { 'class': 'c-aux' }, g);
        drawYAxis(ctx, ga, auxScale, auxPlot, { grid: false });
        drawXAxis(ctx, ga, xs, auxPlot, { grid: gm === 'both', title: xTitle, note: xNote, dataExtent: extent(xv) });
        auxLines.forEach(function (l, k) { ctx.text(ga, auxPlot.x + 4, auxPlot.y - 6 - (auxLines.length - 1 - k) * lineH(), l, 'c-aux-title', 'start'); });
        svg('path', { d: linePath(prows.map(function (r) { return isNum(r[ac]) ? [plot.x + xs.map(r[xc]), auxPlot.y + auxH - auxScale.map(r[ac])] : null; }), true), 'class': 'c-line c-aux-line c-mark' }, ga);
      }
      panels.push({ plot: plot, rows: prows, auxPlot: auxPlot, auxScale: auxScale, g: g, fv: fv });
      // focus items: one per row (x position)
      prows.forEach(function (r) {
        focusItems.push({ x: plot.x + xs.map(r[xc]), y: plot.y + plot.h / 2, panel: panels.length - 1, row: r, xv: r[xc] });
      });
    });
    ctx.plotBounds = panels.length ? panels[0].plot : null;
    // callouts: x (+ y, or on: "observed" | "expected" | a role or column), facet
    function nearest(rr, x) { var best = null, bd = Infinity; rr.forEach(function (r) { var d = Math.abs(r[xc] - x); if (d < bd) { bd = d; best = r; } }); return best; }
    ctx.locate = function (c) {
      var pn = panels[0];
      if (fc && c.facet !== undefined) pn = panels.filter(function (p) { return String(p.fv) === String(c.facet) || dispName(spec, p.fv) === String(c.facet); })[0];
      if (!pn || !isNum(c.x)) return null;
      var x = pn.plot.x + xs.map(c.x), yv2 = c.y;
      if (!isNum(yv2) && c.on !== 'x') {
        var col = !c.on || c.on === 'observed' ? oc : c.on === 'expected' ? ec : (typeof rc[c.on] === 'string' ? rc[c.on] : c.on);
        var nr = nearest(pn.rows, c.x);
        yv2 = nr && col ? nr[col] : null;
      }
      if (!isNum(yv2)) return { x: x, rule: true, plot: pn.plot };
      return { x: x, y: pn.plot.y + pn.plot.h - ys.map(yv2), plot: pn.plot };
    };
    // crosshair hover
    function showAt(hl2, it) {
      var pn = panels[it.panel], r = it.row, plot = pn.plot;
      var x = plot.x + xs.map(r[xc]);
      var yEnd = pn.auxPlot ? pn.auxPlot.y + pn.auxPlot.h : plot.y + plot.h;
      svg('line', { x1: x, x2: x, y1: plot.y, y2: yEnd, 'class': 'c-crosshair' }, hl2);
      if (ec && isNum(r[ec])) svg('circle', { cx: x, cy: plot.y + plot.h - ys.map(r[ec]), r: 3.5, 'class': 'c-hover-dot c-expected' }, hl2);
      if (isNum(r[oc])) svg('circle', { cx: x, cy: plot.y + plot.h - ys.map(r[oc]), r: 4, 'class': 'c-hover-dot c-observed' }, hl2);
      var tr = [{ kind: 'step', cls: 'c-observed', value: cellText(r[oc]), label: spec.observed_label || 'observed' }];
      if (ec) tr.push({ kind: 'line', cls: 'c-expected', value: cellText(r[ec]), label: spec.expected_label || 'expected' });
      if (loc && hic) tr.push({ kind: 'band', cls: 'c-band-key', value: cellText(r[loc]) + '–' + cellText(r[hic]), label: spec.band_label || 'band' });
      if (ac) tr.push({ value: cellText(r[ac]), label: (spec.aux_axis && spec.aux_axis.label) || ac });
      var title = (fc ? dispName(spec, r[fc]) + ', ' : '') + richText(spec.x && spec.x.label ? spec.x.label : xc) + ' ' + cellText(r[xc]);
      tipShow(ctx, x, plot.y + 10, tr, title);
    }
    var items = focusItems.map(function (it) { return { x: it.x, y: it.y, panel: it.panel, row: it.row, xv: it.xv, show: function (hl) { showAt(hl, it); } }; });
    if (fc) items.forEach(function (it) {
      it.hit = function (p) {
        var pn = panels[it.panel].plot;
        var inPanel = p.x >= pn.x - 10 && p.x <= pn.x + pn.w + 10 && p.y >= pn.y - 20 && p.y <= pn.y + pn.h + 60;
        return inPanel ? Math.abs(it.x - p.x) : Infinity;
      };
    });
    bindHover(ctx, items, {
      byX: !fc, cursorKey: 'xv',
      onActivate: function (it) {
        emit('hover', { id: ctx.id, x: it.xv, row: it.row, group: linkGroup(spec) });
        if (opts.linkCursor) setCursor(it.xv, { group: linkGroup(spec), source: ctx.id });
      },
      onLeave: function () { emit('leave', { id: ctx.id }); if (opts.linkCursor) setCursor(null, { group: linkGroup(spec), source: ctx.id }); }
    });
    ctx.crosshair = true;
  };

  // ------------------------------------------------------------------ lines
  R.lines = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var xc = rc.x, yc = rc.y, sc = rc.series, loc = rc.lo, hic = rc.hi, plc = rc.point_label;
    var series = [];
    if (Array.isArray(yc)) {
      yc.forEach(function (c) { series.push({ key: c, name: dispName(spec, c), rows: rows, y: c }); });
    } else if (sc) {
      var keys = uniq(rows.all.map(function (r) { return r[sc]; }));
      keys.forEach(function (k) {
        var rr = rows.filter(function (r) { return r[sc] === k; });
        if (rr.length) series.push({ key: k, name: dispName(spec, k), rows: rr, y: yc });
      });
    } else series.push({ key: '_', name: richText(spec.y && spec.y.label || yc), rows: rows, y: yc });
    var slots = colorSlots(spec, series.map(function (s) { return s.name; }));
    series.forEach(function (s) {
      s.slot = slots[s.name];
      s.pts = s.rows.filter(function (r) { return isNum(toTime(r[xc])) && isNum(r[s.y]); }).sort(function (a, b) { return toTime(a[xc]) - toTime(b[xc]); });
      s.unconnected = (spec.unconnected || []).indexOf(s.key) >= 0 || (spec.unconnected || []).indexOf(s.name) >= 0;
      s.hl = hl.match({ series: [s.key, s.name] });
    });
    var xv = [], yv = [];
    series.forEach(function (s) { s.pts.forEach(function (r) { xv.push(r[xc]); yv.push(r[s.y]); if (loc && isNum(r[loc])) yv.push(r[loc]); if (hic && isNum(r[hic])) yv.push(r[hic]); }); });
    refList(spec).forEach(function (r) { if (r.kind === 'y' || r.kind === 'value') yv.push(r.value); if (r.kind === 'x') xv.push(r.value); });
    (spec.annotations || []).forEach(function (a) { if (isNum(a.x)) xv.push(a.x); if (isNum(a.y)) yv.push(a.y); });
    xv = xv.concat(zoneValues(spec, 'x')); yv = yv.concat(zoneValues(spec, 'y'), zoneValues(spec, 'value'));
    var W = ctx.width, many = series.length > opts.maxDirect || opts.labels === 'legend';
    var maxPts = Math.max.apply(null, series.map(function (s) { return s.pts.length; }).concat([0]));
    // right margin for direct labels
    var labW = 0;
    if (!many && series.length > 1) series.forEach(function (s) { labW = Math.max(labW, ctx.measure(s.name, 'c-direct-label' + (hl.on ? ' c-hl' : ''))); });
    var direct = !many && series.length > 1 && labW < W * 0.28 && spec.direct_labels !== false;
    var L = xyLayout(ctx, null, null, { plotH: plotHeight(ctx, W), xValues: xv, yValues: yv, right: direct ? labW + 18 : 10, xExact: true, xPad: maxPts <= opts.maxDotsMarkers ? 0.04 : 0 });
    var plot = L.plot, xs = L.xs, ys = L.ys;
    var H = plot.y + plot.h + bottomPad(L.xLines);
    resizeSvg(ctx, H); ctx.height = H;
    var g = svg('g', null, ctx.svg), gm = gridMode();
    plotFrame(ctx, g, plot);
    drawYAxis(ctx, g, ys, plot, { grid: gm !== 'none', lines: L.yLines, dataExtent: extent(yv) });
    drawXAxis(ctx, g, xs, plot, { grid: gm === 'both', title: L.xTitle, note: L.xNote, dataExtent: extent(xv) });
    drawZones(ctx, g, plot, xs, ys, {});
    var refsG = svg('g', { 'class': 'c-annotations' }, g);
    drawRefs(ctx, refsG, refList(spec), plot, xs, ys, {});
    var marks = svg('g', { 'class': 'c-marks', 'clip-path': clipRect(ctx, plot, 7) }, g);
    function X(r) { return plot.x + xs.map(r[xc]); }
    function Y(v) { return plot.y + plot.h - ys.map(v); }
    var markers = maxPts <= opts.maxDotsMarkers;
    var items = [];
    series.forEach(function (s) {
      var gs = svg('g', { 'class': 'c-series c-s' + s.slot + hl.cls(s.hl) }, marks);
      if (loc && hic) {
        if (s.pts.length > 40) {
          svg('path', { d: areaPath(s.pts.filter(function (r) { return isNum(r[hic]); }).map(function (r) { return [X(r), Y(r[hic])]; }), s.pts.filter(function (r) { return isNum(r[loc]); }).map(function (r) { return [X(r), Y(r[loc])]; })), 'class': 'c-area c-mark' }, gs);
        } else s.pts.forEach(function (r) {
          if (isNum(r[loc]) && isNum(r[hic])) whisker(gs, X(r), Y(r[loc]), X(r), Y(r[hic]), 'c-errorbar c-mark');
        });
      }
      var single = series.length === 1;
      if (!s.unconnected && s.pts.length > 1) svg('path', { d: linePath(s.pts.map(function (r) { return [X(r), Y(r[s.y])]; }), !!spec.step), 'class': 'c-line c-mark' + (markers ? '' : dashCls(s.slot, single)) }, gs);
      if (markers || s.unconnected || s.pts.length === 1) s.pts.forEach(function (r) {
        marker(gs, s.slot, X(r), Y(r[s.y]), opts.pointRadius + (single ? 0 : 0.5), 'c-dot c-mark' + (s.unconnected ? ' c-dot-open' : ''), single);
      });
      s.pts.forEach(function (r) { items.push({ x: X(r), y: Y(r[s.y]), s: s, r: r }); });
    });
    // point labels (selective: skip overlaps)
    if (plc) {
      var placed = [];
      var lg = svg('g', { 'class': 'c-point-labels' }, g);
      series.forEach(function (s) {
        s.pts.forEach(function (r) {
          var v = r[plc]; if (v === null || v === undefined || v === '') return;
          var str = isNum(v) ? cellText(v) : String(v), w = ctx.measure(str, 'c-point-label');
          var x = X(r), y = Y(r[s.y]) - 8, anchor = 'middle';
          if (x + w / 2 > plot.x + plot.w) anchor = 'end';
          if (x - w / 2 < plot.x) anchor = 'start';
          var bx = anchor === 'middle' ? x - w / 2 : anchor === 'end' ? x - w : x;
          var box = { x: bx, y: y - opts.fontSize, w: w, h: opts.fontSize + 2 };
          var hit = placed.some(function (b) { return !(box.x + box.w < b.x || b.x + b.w < box.x || box.y + box.h < b.y || b.y + b.h < box.y); });
          if (hit) { y = Y(r[s.y]) + opts.fontSize + 6; box.y = y - opts.fontSize; hit = placed.some(function (b) { return !(box.x + box.w < b.x || b.x + b.w < box.x || box.y + box.h < b.y || b.y + b.h < box.y); }); }
          if (hit) return;
          placed.push(box);
          ctx.text(lg, x, y, str, 'c-point-label' + hl.cls(s.hl), anchor);
        });
      });
    }
    drawAnnotations(ctx, refsG, spec.annotations, plot, xs, ys);
    // labels: direct (line ends) or legend
    if (series.length > 1 || spec.legend) {
      var ends = series.map(function (s) { var r = s.pts[s.pts.length - 1]; return r ? { s: s, y: Y(r[s.y]), x: X(r) } : null; }).filter(Boolean).sort(function (a, b) { return a.y - b.y; });
      // direct labels at the line ends. Ends that would touch are nudged apart only when that
      // stays unambiguous: every series ends at the right edge, no two ends coincide, and no
      // label moves far; otherwise (or with spec direct_labels: false) a legend, as before.
      var gapY = opts.fontSize + 1, fits = direct && ends.length > 0 && spec.direct_labels !== false;
      var collide = ends.some(function (e, i) { return i > 0 && e.y - ends[i - 1].y < gapY; });
      if (fits && collide) {
        var atEdge = ends.every(function (e) { return e.x >= plot.x + plot.w - 24; });
        var distinct = ends.every(function (e, i) { return i === 0 || e.y - ends[i - 1].y >= opts.fontSize * 0.5; });
        ends.forEach(function (e, i) { e.ly = i > 0 ? Math.max(e.y, ends[i - 1].ly + gapY) : e.y; });
        var maxY = plot.y + plot.h + 4, minY = plot.y - 6;
        if (ends[ends.length - 1].ly > maxY) {
          ends[ends.length - 1].ly = maxY;
          for (var ei = ends.length - 2; ei >= 0; ei--) ends[ei].ly = Math.min(ends[ei].ly, ends[ei + 1].ly - gapY);
        }
        var moved = Math.max.apply(null, ends.map(function (e) { return Math.abs(e.ly - e.y); }));
        fits = atEdge && distinct && ends[0].ly >= minY && moved <= 1.6 * gapY;
      } else ends.forEach(function (e) { e.ly = e.y; });
      if (fits) {
        var dl = svg('g', { 'class': 'c-direct-labels' }, g);
        var nudged = ends.some(function (e) { return Math.abs(e.ly - e.y) > 0.5; }), px0 = plot.x + plot.w;
        ends.forEach(function (e) {
          var hc = hl.cls(e.s.hl);
          if (!nudged) {
            svg('line', { x1: px0 + 2, x2: px0 + 8, y1: e.y, y2: e.y, 'class': 'c-direct-key c-s' + e.s.slot + hc }, dl);
            if (markers) marker(dl, e.s.slot, px0 + 5, e.y, 3, 'c-dot c-s' + e.s.slot + hc, false);
            ctx.text(dl, px0 + 10, e.y + opts.fontSize * 0.35, e.s.name, 'c-direct-label' + hc, 'start');
          } else {
            // an elbow from the line end to the moved label, the series marker beside the label
            svg('path', { d: 'M' + (px0 + 2) + ',' + e.y.toFixed(1) + 'L' + (px0 + 7) + ',' + e.ly.toFixed(1), 'class': 'c-direct-key c-s' + e.s.slot + hc }, dl);
            if (markers) marker(dl, e.s.slot, px0 + 9.5, e.ly, 2.6, 'c-dot c-s' + e.s.slot + hc, false);
            else svg('line', { x1: px0 + 7, x2: px0 + 11, y1: e.ly, y2: e.ly, 'class': 'c-direct-key c-s' + e.s.slot + hc }, dl);
            ctx.text(dl, px0 + 13, e.ly + opts.fontSize * 0.35, e.s.name, 'c-direct-label' + hc, 'start');
          }
        });
      } else {
        series.forEach(function (s) { legendItem(ctx, s.unconnected ? 'dot' : (markers ? 'linedot' : 'line'), s.slot, s.name, (markers || s.unconnected ? shapeCls(s.slot) : dashCls(s.slot)), hl.legendCls(s.hl)); });
      }
    }
    ctx.plotBounds = plot;
    // callouts: x (+ y, or series: the nearest point of that series; no x = its last point)
    ctx.locate = function (c) {
      var s = null;
      if (c.series !== undefined && c.series !== null) s = series.filter(function (q) { return String(q.key) === String(c.series) || q.name === String(c.series); })[0] || null;
      else if (series.length === 1) s = series[0];
      var xv2 = c.x;
      if (!isNum(toTime(xv2)) && s && s.pts.length) xv2 = s.pts[s.pts.length - 1][xc];
      if (!isNum(toTime(xv2))) return null;
      if (isNum(c.y)) return { x: plot.x + xs.map(xv2), y: Y(c.y) };
      if (s && s.pts.length) {
        var best = null, bd = Infinity;
        s.pts.forEach(function (r) { var d = Math.abs(toTime(r[xc]) - toTime(xv2)); if (d < bd) { bd = d; best = r; } });
        return { x: X(best), y: Y(best[s.y]) };
      }
      return { x: plot.x + xs.map(xv2), rule: true };
    };
    var crosshair = opts.crosshair && maxPts >= 8 && xs.type !== 'band';
    if (crosshair) {
      var xsAll = uniq(items.map(function (it) { return toTime(it.r[xc]); })).sort(function (a, b) { return a - b; });
      var cItems = xsAll.map(function (xvv) {
        var px = plot.x + xs.map(xvv);
        return { x: px, y: plot.y + plot.h / 2, xv: xvv, show: function (hl) {
          svg('line', { x1: px, x2: px, y1: plot.y, y2: plot.y + plot.h, 'class': 'c-crosshair' }, hl);
          var tr = [];
          series.forEach(function (s) {
            var best = null, bd = Infinity;
            s.pts.forEach(function (r) { var d = Math.abs(toTime(r[xc]) - xvv); if (d < bd) { bd = d; best = r; } });
            if (!best || Math.abs(X(best) - px) > Math.max(12, plot.w / Math.max(1, xsAll.length))) return;
            svg('circle', { cx: X(best), cy: Y(best[s.y]), r: 4, 'class': 'c-hover-dot c-s' + s.slot }, hl);
            var vv = ys.fmt(best[s.y]);
            tr.push({ kind: markers ? 'linedot' : 'line', slot: s.slot, cls: (markers ? shapeCls(s.slot, series.length < 2) : dashCls(s.slot, series.length < 2)).trim(), value: vv, label: s.name });
          });
          tipShow(ctx, px, plot.y + 8, tr, richText(spec.x && spec.x.label || xc) + ' ' + richText(xs.fmt(xvv)));
        } };
      });
      bindHover(ctx, cItems, {
        byX: true, cursorKey: 'xv',
        onActivate: function (it) {
          emit('hover', { id: ctx.id, x: it.xv, group: linkGroup(spec) });
          if (opts.linkCursor) setCursor(it.xv, { group: linkGroup(spec), source: ctx.id });
        },
        onLeave: function () { emit('leave', { id: ctx.id }); if (opts.linkCursor) setCursor(null, { group: linkGroup(spec), source: ctx.id }); }
      });
      ctx.crosshair = true;
    } else {
      bindHover(ctx, items.map(function (it) {
        return { x: it.x, y: it.y, show: function (hl) {
          svg('circle', { cx: it.x, cy: it.y, r: 5.5, 'class': 'c-hover-dot c-s' + it.s.slot }, hl);
          var tr = [{ kind: 'dot', slot: it.s.slot, cls: shapeCls(it.s.slot, series.length < 2).trim(), value: ys.fmt(it.r[it.s.y]), label: series.length > 1 ? it.s.name : richText(spec.y && spec.y.label || '') }];
          if (loc && hic && isNum(it.r[loc])) tr.push({ value: richText(ys.fmt(it.r[loc])) + '\u2013' + richText(ys.fmt(it.r[hic])), label: 'interval' });
          if (plc && it.r[plc] !== null && it.r[plc] !== undefined) tr.push({ value: cellText(it.r[plc]), label: colLabel(spec, plc) });
          tipShow(ctx, it.x, it.y, tr, richText(spec.x && spec.x.label || xc) + ' ' + richText(xs.fmt(it.r[xc])));
        } };
      }), { maxDist: 40 });
    }
  };

  // ------------------------------------------------------------------ scatter
  R.scatter = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var xc = rc.x, yc = rc.y, sc = rc.series, lc = rc.label;
    var names = sc ? uniq(rows.all.map(function (r) { return dispName(spec, r[sc]); })) : ['_'];
    var slots = colorSlots(spec, names);
    var pts = rows.filter(function (r) { return isNum(r[xc]) && isNum(r[yc]); });
    var xv = [], yv = [];
    pts.forEach(function (r) {
      xv.push(r[xc]); yv.push(r[yc]);
      ['xlo', 'xhi'].forEach(function (k) { if (rc[k] && isNum(r[rc[k]])) xv.push(r[rc[k]]); });
      ['ylo', 'yhi'].forEach(function (k) { if (rc[k] && isNum(r[rc[k]])) yv.push(r[rc[k]]); });
    });
    refList(spec).forEach(function (r) { if (r.kind === 'y') yv.push(r.value); if (r.kind === 'x') xv.push(r.value); });
    xv = xv.concat(zoneValues(spec, 'x')); yv = yv.concat(zoneValues(spec, 'y'), zoneValues(spec, 'value'));
    var W = ctx.width;
    var L = xyLayout(ctx, null, null, { plotH: plotHeight(ctx, W), xValues: xv, yValues: yv, right: 12, xExact: true, xPad: 0.04 });
    var plot = L.plot, xs = L.xs, ys = L.ys;
    var H = plot.y + plot.h + bottomPad(L.xLines);
    resizeSvg(ctx, H); ctx.height = H;
    var g = svg('g', null, ctx.svg), gm = gridMode();
    plotFrame(ctx, g, plot);
    drawYAxis(ctx, g, ys, plot, { grid: gm !== 'none', lines: L.yLines, dataExtent: extent(yv) });
    drawXAxis(ctx, g, xs, plot, { grid: gm === 'both', title: L.xTitle, note: L.xNote, dataExtent: extent(xv) });
    drawZones(ctx, g, plot, xs, ys, {});
    var ann = svg('g', { 'class': 'c-annotations' }, g);
    drawRefs(ctx, ann, refList(spec), plot, xs, ys, {});
    var marks = svg('g', { 'class': 'c-marks', 'clip-path': clipRect(ctx, plot, 7) }, g);
    var items = [], placed = [];
    var lg = svg('g', { 'class': 'c-point-labels' }, g);
    pts.forEach(function (r) {
      var name = sc ? dispName(spec, r[sc]) : '_', slot = slots[name];
      var x = plot.x + xs.map(r[xc]), y = plot.y + plot.h - ys.map(r[yc]);
      var on = hl.match({ series: sc ? [r[sc], name] : null, rows: lc ? [r[lc], dispName(spec, r[lc])] : null });
      var gs = svg('g', { 'class': 'c-series c-s' + slot + hl.cls(on) }, marks);
      if (rc.xlo && rc.xhi && isNum(r[rc.xlo]) && isNum(r[rc.xhi])) whisker(gs, plot.x + xs.map(r[rc.xlo]), y, plot.x + xs.map(r[rc.xhi]), y, 'c-errorbar c-mark');
      if (rc.ylo && rc.yhi && isNum(r[rc.ylo]) && isNum(r[rc.yhi])) whisker(gs, x, plot.y + plot.h - ys.map(r[rc.ylo]), x, plot.y + plot.h - ys.map(r[rc.yhi]), 'c-errorbar c-mark');
      marker(gs, slot, x, y, opts.pointRadius + 0.5, 'c-dot c-mark', !sc || names.length < 2);
      items.push({ x: x, y: y, r: r, slot: slot, name: name });
      if (lc && pts.length <= 16 && r[lc] !== null && r[lc] !== undefined) {
        var str = String(r[lc]), w = ctx.measure(str, 'c-point-label');
        var anchor = x + 7 + w > plot.x + plot.w ? 'end' : 'start';
        var hasXW = rc.xlo && rc.xhi && isNum(r[rc.xlo]) && isNum(r[rc.xhi]);
        var ly = hasXW ? y - 7 : y + 4; // above a horizontal whisker, else beside the point
        var bx = anchor === 'end' ? x - 7 - w : x + 7, box = { x: bx, y: ly - opts.fontSize + 1, w: w, h: opts.fontSize };
        if (!placed.some(function (b) { return !(box.x + box.w < b.x || b.x + b.w < box.x || box.y + box.h < b.y || b.y + b.h < box.y); })) {
          placed.push(box); ctx.text(lg, anchor === 'end' ? x - 7 : x + 7, ly, str, 'c-point-label' + hl.cls(on), anchor);
        }
      }
    });
    drawAnnotations(ctx, ann, spec.annotations, plot, xs, ys);
    var serRaw = sc ? rawOf(spec, rows.all, sc) : null;
    if (sc && names.length > 1) names.forEach(function (n) { legendItem(ctx, 'dot', slots[n], n, shapeCls(slots[n]), hl.on && hl.is('series', serRaw(n)) ? ' c-legend-hl' : hl.on && !hl.hits.other ? ' c-legend-muted' : ''); });
    highlightLegend(ctx, 'dot', sc ? hlSlot(names, slots) : slots['_'] || DEF_SLOT, '');
    ctx.plotBounds = plot;
    // callouts: label (a point's label) or x + y
    ctx.locate = function (c) {
      if (c.label !== undefined && lc) {
        var it = items.filter(function (q) { return String(q.r[lc]) === String(c.label) || dispName(spec, q.r[lc]) === String(c.label); })[0];
        return it ? { x: it.x, y: it.y } : null;
      }
      if (isNum(c.x) && isNum(c.y)) return { x: plot.x + xs.map(c.x), y: plot.y + plot.h - ys.map(c.y) };
      return isNum(c.x) ? { x: plot.x + xs.map(c.x), rule: true } : null;
    };
    bindHover(ctx, items.map(function (it) {
      return { x: it.x, y: it.y, show: function (hl) {
        svg('circle', { cx: it.x, cy: it.y, r: 6, 'class': 'c-hover-dot c-s' + it.slot }, hl);
        var tr = [{ kind: 'dot', slot: it.slot, value: ys.fmt(it.r[yc]), label: richText(spec.y && spec.y.label || yc) },
          { value: xs.fmt(it.r[xc]), label: richText(spec.x && spec.x.label || xc) }];
        tipShow(ctx, it.x, it.y, tr, lc ? it.r[lc] : (sc ? it.name : ''));
      } };
    }), { maxDist: 30 });
  };

  // ------------------------------------------------------------------ categorical layout (rows)
  function rowLayout(ctx, labels, groups, o) {
    // returns {labelW, stacked, rowH, positions[], groupHeaders[]}
    var W = ctx.width, maxW = 0;
    // measured as drawn: highlighted row labels are bold
    var lcls = 'c-cat-label' + (ctx.hl && ctx.hl.on ? ' c-hl' : '');
    labels.forEach(function (l) { maxW = Math.max(maxW, ctx.measure(l, lcls)); });
    var budget = Math.min(W * 0.42, 260);
    var stacked = maxW > budget;
    var labelW = stacked ? 0 : Math.ceil(maxW) + 12;
    var rowH = o.rowH || opts.rowHeight;
    if (stacked) rowH += opts.fontSize + 3;
    return { labelW: labelW, stacked: stacked, rowH: rowH };
  }
  /* Stacked row labels (the label above its row, when a label column would take too much of the
     width): each label wrapped to the chart's width, never cut. Returns the lines per label and
     extra(i), the height its lines after the first add to row i. */
  function stackedLabels(ctx, lay, labels) {
    var cls = 'c-cat-label c-hl';
    var lines = lay.stacked ? labels.map(function (l) { var w = wrapText(ctx, l, ctx.width - 4, cls); return w.length ? w : [String(l)]; }) : null;
    return { lines: lines, extra: function (i) { return lines && lines[i] ? (lines[i].length - 1) * lineH() : 0; } };
  }
  function drawStackedLabel(ctx, g, x, yFirst, lines, cls) {
    lines.forEach(function (l, k) { ctx.text(g, x, yFirst + k * lineH(), l, cls + ' c-halo', 'start'); });
  }

  // ------------------------------------------------------------------ interval_dots
  /* spec.collapse: true (every group), a list of groups (raw or shown), or {groups, label}.
     A collapsed group draws one summary row (each value as a small dot on its min-max range);
     the data table keeps every row. label: "{n} runs" style template ({n}, {group}). */
  function collapseSpec(spec, groups) {
    var c = spec.collapse;
    if (!c || !groups.length || groups[0] === null) return null;
    var list = c === true ? true : Array.isArray(c) || typeof c === 'string' ? c : c.groups === undefined ? true : c.groups;
    var names = list === true ? null : (Array.isArray(list) ? list : [list]).map(String);
    var set = groups.filter(function (gv) { return !names || names.indexOf(String(gv)) >= 0 || names.indexOf(dispName(spec, gv)) >= 0; });
    if (!set.length) return null;
    return { set: set, label: (c && typeof c === 'object' && !Array.isArray(c) && c.label) || '{n} rows' };
  }
  /* A group header: the name wrapped to the chart width (never cut); extra = the height its
     lines after the first add to the row stack. */
  function groupHead(ctx, text) {
    var lines = wrapText(ctx, text, ctx.width - 2, 'c-group-label');
    if (!lines.length) lines = [String(text)];
    var lh = Math.max(lineH(), Math.ceil(ctx.fontPx('c-group-label')) + 3);
    return { lines: lines, lh: lh, extra: (lines.length - 1) * lh };
  }
  function drawGroupHead(ctx, g, hd, x2) {
    var n = hd.lines.length;
    hd.lines.forEach(function (l, k) { ctx.text(g, 0, hd.y - (n - 1 - k) * hd.lh, l, 'c-group-label c-halo', 'start'); });
    groupRule(ctx, g, hd.y, hd.lines[n - 1], 0, x2);
  }
  function groupRule(ctx, g, y, text, x1, x2) {
    var w = ctx.measure(text, 'c-group-label');
    if (x1 + w + 10 < x2) svg('line', { x1: x1 + w + 8, x2: x2, y1: y - opts.fontSize * 0.32, y2: y - opts.fontSize * 0.32, 'class': 'c-group-rule' }, g);
  }
  /* One summary row: every value as a small dot on a line from the smallest to the largest. */
  function summaryRow(ctx, marks, X, yy, vals, slotOf, hlCls) {
    var v = vals.filter(function (o) { return isNum(o.v); });
    if (!v.length) return;
    var lo = Math.min.apply(null, v.map(function (o) { return o.v; })), hi = Math.max.apply(null, v.map(function (o) { return o.v; }));
    var gs = svg('g', { 'class': 'c-summary' + (hlCls || '') }, marks);
    svg('line', { x1: X(lo), x2: X(hi), y1: yy, y2: yy, 'class': 'c-summary-range c-mark' }, gs);
    v.forEach(function (o) { marker(gs, o.slot || DEF_SLOT, X(o.v), yy, Math.max(2.2, opts.pointRadius - 1), 'c-dot c-summary-dot c-mark c-s' + (o.slot || DEF_SLOT), !slotOf); });
  }
  R.interval_dots = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var lc = rc.label, vc = rc.value, loc = rc.lo, hic = rc.hi, gc = rc.group, sc = rc.series;
    var vax = spec[valueAxisName(spec)] || {};
    var groups = gc ? uniq(rows.map(function (r) { return r[gc]; })) : [null];
    var names = sc ? uniq(rows.all.map(function (r) { return dispName(spec, r[sc]); })) : [];
    var slots = colorSlots(spec, names);
    var col = gc ? collapseSpec(spec, groups) : null;
    function collapsed(gv) { return !!col && col.set.indexOf(gv) >= 0; }
    var ordered = [];
    groups.forEach(function (gv) { rows.forEach(function (r) { if (!gc || r[gc] === gv) ordered.push(r); }); });
    var labels = ordered.map(function (r) { return dispName(spec, r[lc]); });
    function sumLabel(gv) {
      var n = ordered.filter(function (r) { return r[gc] === gv; }).length;
      return col.label.replace(/\{n\}/g, fmtNum(n, 0)).replace(/\{group\}/g, dispName(spec, gv));
    }
    var shown = labels.filter(function (l, i) { return !collapsed(ordered[i][gc]); });
    if (col) col.set.forEach(function (gv) { shown.push(sumLabel(gv)); });
    var lay = rowLayout(ctx, shown, groups, { rowH: opts.rowHeight });
    var W = ctx.width;
    var vv = [];
    ordered.forEach(function (r) { [vc, loc, hic].forEach(function (c) { if (c && isNum(r[c])) vv.push(r[c]); }); });
    var refs = refList(spec);
    refs.forEach(function (r) { if (isNum(r.value)) vv.push(r.value); });
    vv = vv.concat(zoneValues(spec, 'value'), zoneValues(spec, 'x'));
    var groupH = gc ? opts.fontSize + 14 : 0, groupGap = gc ? 6 : 0;
    var nRows = ordered.filter(function (r) { return !gc || !collapsed(r[gc]); }).length + (col ? col.set.length : 0);
    var topAxis = nRows > 14;
    var top = topAxis ? opts.fontSize + 16 : 6;
    var plot = { x: lay.labelW + 6, y: top, w: Math.max(80, W - lay.labelW - 18), h: 0 };
    var xs = makeScale(vax, vv, plot.w, { horizontal: true, zero: false });
    var LL = laneLayout(ctx, spec, plot, xs), lane = LL.h;
    var SL = stackedLabels(ctx, lay, labels);
    // y positions
    var y = plot.y + lane, pos = [], tops = [], headers = [], sums = [];
    groups.forEach(function (gv, gi) {
      if (gc) {
        if (gi > 0) y += groupGap;
        var gh = groupHead(ctx, dispName(spec, gv));
        headers.push({ y: y + groupH - 6 + gh.extra, text: dispName(spec, gv), lines: gh.lines, lh: gh.lh, gv: gv });
        y += groupH + gh.extra;
      }
      if (gc && collapsed(gv)) {
        sums.push({ gv: gv, top: y, y: lay.stacked ? y + opts.fontSize + 3 + opts.rowHeight / 2 : y + lay.rowH / 2, label: sumLabel(gv) });
        y += lay.rowH;
        return;
      }
      ordered.forEach(function (r, i) {
        if (!gc || r[gc] === gv) {
          tops[i] = y;
          pos[i] = lay.stacked ? y + opts.fontSize + 3 + opts.rowHeight / 2 + SL.extra(i) : y + lay.rowH / 2;
          y += lay.rowH + SL.extra(i);
        }
      });
    });
    plot.h = y - plot.y + 4;
    var xNote = axisNote(vax), xLines = titleLines(ctx, axisTitle(vax), xNote, W - 4).length;
    var H = plot.y + plot.h + bottomPad(xLines);
    resizeSvg(ctx, H); ctx.height = H;
    var g = svg('g', null, ctx.svg), gm = gridMode();
    plotFrame(ctx, g, plot);
    drawXAxis(ctx, g, xs, plot, { grid: gm !== 'none', title: axisTitle(vax), note: xNote });
    if (topAxis) {
      var ga = svg('g', { 'class': 'c-axis c-axis-x c-axis-top' }, g), lastR = -Infinity;
      xs.ticks.forEach(function (tk) {
        var x = plot.x + xs.mapT(tk.t), w = ctx.measure(tk.label, 'c-tick-label');
        var anchor = x + w / 2 > ctx.width ? 'end' : x - w / 2 < 0 ? 'start' : 'middle';
        var lx = anchor === 'end' ? ctx.width : anchor === 'start' ? Math.max(0, x - 4) : x;
        var left = anchor === 'end' ? lx - w : anchor === 'start' ? lx : lx - w / 2;
        if (x < plot.x - 1 || x > plot.x + plot.w + 1 || left < lastR + 6) return;
        ctx.text(ga, lx, opts.fontSize + 1, tk.label, 'c-tick-label', anchor);
        lastR = left + w;
      });
    }
    var laneY = lane ? plot.y + lane - 6 : undefined;
    drawZones(ctx, g, plot, xs, null, { valueIsX: true, lane: laneY, laneFix: LL.fixed });
    var ann = svg('g', { 'class': 'c-annotations' }, g);
    drawRefs(ctx, ann, refs, plot, xs, null, { valueIsX: true, lane: laneY, laneFix: LL.fixed });
    headers.forEach(function (hd) { drawGroupHead(ctx, g, hd, plot.x + plot.w); });
    var marks = svg('g', { 'class': 'c-marks' }, g);
    var X = function (v) { var m = xs.map(v); return plot.x + (isNum(m) ? clamp(m, 0, plot.w) : 0); };
    var items = [];
    ordered.forEach(function (r, i) {
      if (gc && collapsed(r[gc])) return;
      var yy = pos[i], slot = sc ? slots[dispName(spec, r[sc])] : DEF_SLOT;
      var on = hl.match({ rows: [r[lc], labels[i]], groups: gc ? [r[gc], dispName(spec, r[gc])] : null, series: sc ? [r[sc], dispName(spec, r[sc])] : null });
      var gs = svg('g', { 'class': 'c-series c-s' + slot + hl.cls(on) }, marks);
      if (lay.stacked) drawStackedLabel(ctx, g, plot.x, tops[i] + opts.fontSize, SL.lines[i], 'c-cat-label' + hl.cls(on));
      else ctx.text(g, lay.labelW, yy + opts.fontSize * 0.35, labels[i], 'c-cat-label' + hl.cls(on), 'end');
      if (loc && hic && isNum(r[loc]) && isNum(r[hic])) {
        var a = xs.map(r[loc]), b = xs.map(r[hic]);
        var x1 = X(r[loc]), x2 = X(r[hic]);
        if (!isNum(a)) { a = -1; x1 = plot.x; }
        whisker(gs, x1, yy, x2, yy, 'c-interval c-mark', a >= 0, b <= plot.w);
        if (a < 0) svg('path', { d: 'M' + (plot.x + 5) + ',' + (yy - 4) + 'L' + plot.x + ',' + yy + 'L' + (plot.x + 5) + ',' + (yy + 4), 'class': 'c-clip-arrow' }, gs);
        if (b > plot.w) svg('path', { d: 'M' + (plot.x + plot.w - 5) + ',' + (yy - 4) + 'L' + (plot.x + plot.w) + ',' + yy + 'L' + (plot.x + plot.w - 5) + ',' + (yy + 4), 'class': 'c-clip-arrow' }, gs);
      }
      if (isNum(r[vc])) {
        var vm = xs.map(r[vc]), inside = isNum(vm) && vm >= -0.5 && vm <= plot.w + 0.5;
        marker(gs, slot, X(r[vc]), yy, opts.pointRadius + 0.5, 'c-dot c-mark' + (inside ? '' : ' c-dot-open'), !sc || names.length < 2);
      }
      items.push({ x: isNum(r[vc]) ? X(r[vc]) : plot.x, y: yy, r: r, i: i, slot: slot, top: tops[i], h: lay.rowH + SL.extra(i) });
    });
    sums.forEach(function (sm) {
      var rr = ordered.filter(function (r) { return r[gc] === sm.gv; });
      var on = hl.match({ groups: [sm.gv, dispName(spec, sm.gv)], rows: rr.reduce(function (a, r) { return a.concat([r[lc], dispName(spec, r[lc])]); }, []) });
      if (lay.stacked) ctx.text(g, plot.x, sm.top + opts.fontSize, sm.label, 'c-cat-label c-summary-label' + hl.cls(on), 'start');
      else ctx.text(g, lay.labelW, sm.y + opts.fontSize * 0.35, sm.label, 'c-cat-label c-summary-label' + hl.cls(on), 'end');
      summaryRow(ctx, marks, X, sm.y, rr.map(function (r) { return { v: r[vc], slot: sc ? slots[dispName(spec, r[sc])] : DEF_SLOT }; }), sc && names.length > 1, hl.cls(on));
      var vs = rr.map(function (r) { return r[vc]; }).filter(isNum);
      items.push({ x: vs.length ? X(median(vs)) : plot.x, y: sm.y, sum: sm, rr: rr, top: sm.top, slot: sc ? hlSlot(names, slots) || DEF_SLOT : DEF_SLOT });
    });
    var serRaw = sc ? rawOf(spec, rows.all, sc) : null;
    if (sc && names.length > 1) names.forEach(function (n) { legendItem(ctx, 'dot', slots[n], n, shapeCls(slots[n]), hl.on && hl.hits.series ? hl.legendCls(hl.is('series', serRaw(n))) : ''); });
    highlightLegend(ctx, 'dot', sc ? hlSlot(names, slots) : DEF_SLOT, '');
    ctx.plotBounds = plot;
    // callouts: label (a row; a collapsed row's group summary) and optionally value / at: "lo" | "hi"
    ctx.locate = function (c) {
      var key = c.label !== undefined ? String(c.label) : null, it = null;
      var inGroup = function (r) { return c.group === undefined || !gc || String(r[gc]) === String(c.group) || dispName(spec, r[gc]) === String(c.group); };
      if (key !== null) it = items.filter(function (q) { return q.r && inGroup(q.r) && (String(q.r[lc]) === key || dispName(spec, q.r[lc]) === key); })[0];
      if (!it && key !== null) it = items.filter(function (q) { return q.sum && (String(q.sum.gv) === key || dispName(spec, q.sum.gv) === key || q.rr.some(function (r) { return String(r[lc]) === key || dispName(spec, r[lc]) === key; })); })[0];
      if (!it) return null;
      var v = isNum(c.value) ? c.value : isNum(c.x) ? c.x : null;
      if (v === null && it.r) v = c.at === 'lo' ? it.r[loc] : c.at === 'hi' ? it.r[hic] : it.r[vc];
      if (v === null && it.sum) { var rv = it.rr.filter(function (r) { return String(r[lc]) === key || dispName(spec, r[lc]) === key; })[0]; v = rv ? rv[vc] : median(it.rr.map(function (r) { return r[vc]; })); }
      return isNum(v) ? { x: X(v), y: it.y } : { x: it.x, y: it.y };
    };
    bindHover(ctx, items.map(function (it) {
      return { x: it.x, y: it.y, hit: function (p) { return (p.y >= it.top - 1 && p.y <= it.top + (it.h || lay.rowH) + 1) ? Math.abs(p.y - it.y) : Infinity; }, show: function (hl2) {
        svg('rect', { x: 0, y: it.top, width: ctx.width, height: it.h || lay.rowH, 'class': 'c-row-highlight' }, hl2);
        if (it.sum) {
          var vs = it.rr.map(function (r) { return r[vc]; }).filter(isNum);
          tipShow(ctx, it.x, it.y, [{ value: fmtNum(it.rr.length, 0), label: 'rows (all in the data table)' },
            { value: richText(xs.fmt(Math.min.apply(null, vs))) + ' to ' + richText(xs.fmt(Math.max.apply(null, vs))), label: 'range of ' + richText(vax.label || vc) },
            { value: richText(xs.fmt(median(vs))), label: 'median' }], dispName(spec, it.sum.gv));
          return;
        }
        var r = it.r, tr = [{ kind: 'dot', slot: it.slot, value: xs.fmt(r[vc]), label: richText(vax.label || vc) }];
        if (loc && hic) tr.push({ value: richText(xs.fmt(r[loc])) + ' to ' + richText(xs.fmt(r[hic])), label: 'interval' });
        if (gc) tr.push({ value: dispName(spec, r[gc]), label: colLabel(spec, gc) });
        if (sc) tr.push({ value: dispName(spec, r[sc]), label: colLabel(spec, sc) });
        tipShow(ctx, it.x, it.y, tr, dispName(spec, r[lc]));
      } };
    }), { maxDist: Infinity });
  };

  // ------------------------------------------------------------------ bars
  R.bars = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var lc = rc.label, vc = rc.value, sc = rc.series, gc = rc.group, loc = rc.lo, hic = rc.hi;
    var stack = rc.stack, wideStack = Array.isArray(stack);
    var vax = spec[valueAxisName(spec)] || {};
    // categories in data order (grouped)
    var groups = gc ? uniq(rows.map(function (r) { return r[gc]; })) : [null];
    var cats = [];
    groups.forEach(function (gv) { rows.forEach(function (r) { if ((!gc || r[gc] === gv) && cats.indexOf(r[lc]) < 0) cats.push(r[lc]); }); });
    // segments / series
    var segNames;
    if (wideStack) { segNames = stack.map(function (c) { return dispName(spec, c); }); }
    else if (stack) { segNames = uniq(rows.all.map(function (r) { return dispName(spec, r[stack]); })); }
    else if (sc) { segNames = uniq(rows.all.map(function (r) { return dispName(spec, r[sc]); })); }
    else segNames = [richText(vax.label || vc)];
    var slots = colorSlots(spec, segNames);
    var stacked = !!stack;
    // build cells: cat -> [{name, value, lo, hi, row}]
    var cells = cats.map(function (c) {
      var rr = rows.filter(function (r) { return r[lc] === c; });
      var list = [];
      if (wideStack) stack.forEach(function (col) { list.push({ name: dispName(spec, col), key: col, value: rr[0] ? rr[0][col] : null, row: rr[0] }); });
      else rr.forEach(function (r) { var k = stack ? r[stack] : sc ? r[sc] : null; list.push({ name: stack ? dispName(spec, r[stack]) : sc ? dispName(spec, r[sc]) : segNames[0], key: k, value: r[vc], lo: loc ? r[loc] : null, hi: hic ? r[hic] : null, row: r }); });
      if (!stacked && sc) list.sort(function (a, b) { return segNames.indexOf(a.name) - segNames.indexOf(b.name); });
      return { cat: c, label: dispName(spec, c), list: list, group: gc && rr[0] ? rr[0][gc] : null };
    });
    var col = gc ? collapseSpec(spec, groups) : null;
    function collapsed(gv) { return !!col && col.set.indexOf(gv) >= 0; }
    // highlight: a bar is highlighted by its category, its group or its series / segment
    var anyCatHit = hl.on && cells.some(function (c) { return hl.is('rows', [c.cat, c.label]) || (gc && hl.is('groups', [c.group, dispName(spec, c.group)])); });
    cells.forEach(function (c) {
      c.on = hl.is('rows', [c.cat, c.label]) || (gc && hl.is('groups', [c.group, dispName(spec, c.group)]));
      c.list.forEach(function (s) { s.on = hl.match({ rows: [c.cat, c.label], groups: gc ? [c.group, dispName(spec, c.group)] : null, series: (stack || sc) ? [s.key, s.name] : null }); });
      c.labelCls = anyCatHit ? hl.cls(c.on) : '';
    });
    var vals = [];
    cells.forEach(function (c) {
      if (stacked) { var pos = 0, neg = 0; c.list.forEach(function (s) { if (isNum(s.value)) { if (s.value >= 0) pos += s.value; else neg += s.value; } }); vals.push(pos, neg); c.total = pos + neg; }
      else c.list.forEach(function (s) { [s.value, s.lo, s.hi].forEach(function (v) { if (isNum(v)) vals.push(v); }); });
    });
    refList(spec).forEach(function (r) { if (isNum(r.value)) vals.push(r.value); });
    vals = vals.concat(zoneValues(spec, 'value'), zoneValues(spec, valueAxisName(spec)));
    var W = ctx.width;
    var perCat = stacked ? 1 : Math.max(1, Math.max.apply(null, cells.map(function (c) { return c.list.length; }).concat([1])));
    var thick = Math.min(24, opts.barThickness);
    var labelsW = cells.map(function (c) { return ctx.measure(c.label, 'c-cat-label'); });
    var maxLab = Math.max.apply(null, labelsW.concat([0]));
    var orient = col ? 'h' : spec.orientation || (function () {
      var bandW = (W - 60) / cats.length;
      return (cats.length <= 8 && maxLab + 8 <= bandW && bandW >= perCat * (thick + 2) + 8) ? 'v' : 'h';
    })();
    var gm = gridMode(), items = [];
    var nShown = cells.filter(function (c) { return !collapsed(c.group); }).length;
    var showVals = spec.value_labels !== false && !stacked && nShown * perCat <= 12;
    var showTotals = stacked && spec.value_labels !== false && nShown <= 12;
    function sumLabel(gv) {
      var n = cells.filter(function (c) { return c.group === gv; }).length;
      return col.label.replace(/\{n\}/g, fmtNum(n, 0)).replace(/\{group\}/g, dispName(spec, gv));
    }
    if (orient === 'h') {
      var shownLabels = cells.filter(function (c) { return !collapsed(c.group); }).map(function (c) { return c.label; });
      if (col) col.set.forEach(function (gv) { shownLabels.push(sumLabel(gv)); });
      var lay = rowLayout(ctx, shownLabels, groups, { rowH: Math.max(opts.rowHeight, perCat * (thick + 2) + 8) });
      var groupH = gc ? opts.fontSize + 14 : 0, groupGap = gc ? 6 : 0;
      var valW = showVals || showTotals ? 46 : 10;
      var plot = { x: lay.labelW + 6, y: 6, w: Math.max(80, W - lay.labelW - 12 - valW), h: 0 };
      var xs = makeScale(vax, vals, plot.w, { horizontal: true, zero: true });
      var LL = laneLayout(ctx, spec, plot, xs), lane = LL.h;
      var SL = stackedLabels(ctx, lay, cells.map(function (c) { return c.label; }));
      var y = plot.y + lane, pos = [], heads = [], sums = [];
      groups.forEach(function (gv, gi) {
        if (gc) {
          if (gi > 0) y += groupGap;
          var gh = groupHead(ctx, dispName(spec, gv));
          heads.push({ y: y + groupH - 6 + gh.extra, text: dispName(spec, gv), lines: gh.lines, lh: gh.lh, gv: gv });
          y += groupH + gh.extra;
        }
        if (gc && collapsed(gv)) { sums.push({ gv: gv, top: y + (lay.stacked ? opts.fontSize + 2 : 0), label: sumLabel(gv) }); y += lay.rowH; return; }
        cells.forEach(function (c, i) { if (!gc || c.group === gv) { pos[i] = y + (lay.stacked ? opts.fontSize + 2 + SL.extra(i) : 0); y += lay.rowH + SL.extra(i); } });
      });
      plot.h = y - plot.y + 2;
      var xNote = axisNote(vax), xLines = titleLines(ctx, axisTitle(vax), xNote, W - 4).length;
      var H = plot.y + plot.h + bottomPad(xLines);
      resizeSvg(ctx, H); ctx.height = H;
      var g = svg('g', null, ctx.svg);
      plotFrame(ctx, g, plot);
      drawXAxis(ctx, g, xs, plot, { grid: gm !== 'none', title: axisTitle(vax), note: xNote });
      var laneY = lane ? plot.y + lane - 6 : undefined;
      drawZones(ctx, g, plot, xs, null, { valueIsX: true, lane: laneY, laneFix: LL.fixed });
      var marks = svg('g', { 'class': 'c-marks' }, g);
      var base = plot.x + clamp(xs.map(xs.type === 'linear' ? 0 : xs.inv(xs.lo)), 0, plot.w);
      var inner = lay.rowH - (lay.stacked ? opts.fontSize + 2 : 0);
      cells.forEach(function (c, i) {
        if (gc && collapsed(c.group)) return;
        var rowTop = pos[i];
        if (lay.stacked) drawStackedLabel(ctx, g, plot.x, rowTop - 4 - SL.extra(i), SL.lines[i], 'c-cat-label' + c.labelCls);
        else ctx.text(g, lay.labelW, rowTop + inner / 2 + opts.fontSize * 0.35, c.label, 'c-cat-label' + c.labelCls, 'end');
        var bandStart = rowTop + (inner - (stacked ? thick : perCat * (thick + 2) - 2)) / 2;
        c.top = rowTop; c.cy = bandStart + (stacked ? thick : perCat * (thick + 2) - 2) / 2;
        if (stacked) {
          var acc = 0, segs = c.list.filter(function (s) { return isNum(s.value) && s.value > 0; });
          segs.forEach(function (s, k) {
            var x0 = plot.x + xs.map(acc), x1 = plot.x + xs.map(acc + s.value);
            var last = k === segs.length - 1, w = Math.max(0, x1 - x0 - (last ? 0 : 2));
            var p = svg('path', { d: last ? barPath(x0, bandStart, w, thick, 'right') : 'M' + x0 + ',' + bandStart + 'h' + w + 'v' + thick + 'h' + (-w) + 'Z', 'class': 'c-bar c-mark c-s' + slots[s.name] + hl.cls(s.on) }, marks);
            items.push({ x: (x0 + x1) / 2, y: bandStart + thick / 2, c: c, s: s, el: p, w: x1 - x0, hgt: thick, x0: x0, y0: bandStart, end: x1 });
            acc += s.value;
          });
          c.end = plot.x + xs.map(acc);
          if (showTotals && isNum(c.total)) ctx.text(g, plot.x + xs.map(acc) + 5, bandStart + thick / 2 + opts.fontSize * 0.35, xs.fmt(c.total), 'c-value-label' + c.labelCls, 'start');
        } else {
          c.list.forEach(function (s, k) {
            if (!isNum(s.value)) return;
            var slot = slots[s.name], by = bandStart + k * (thick + 2);
            var xv = plot.x + clamp(xs.map(s.value), 0, plot.w);
            var x0 = Math.min(base, xv), w = Math.abs(xv - base);
            var gb = hl.on ? svg('g', { 'class': 'c-bar-g' + hl.cls(s.on) }, marks) : marks;
            var p = svg('path', { d: barPath(x0, by, Math.max(w, 0.5), thick, 'right'), 'class': 'c-bar c-mark c-s' + slot }, gb);
            if (isNum(s.lo) && isNum(s.hi)) {
              var a = plot.x + clamp(xs.map(s.lo), 0, plot.w), b = plot.x + clamp(xs.map(s.hi), 0, plot.w);
              svg('line', { x1: a, x2: b, y1: by + thick / 2, y2: by + thick / 2, 'class': 'c-errorbar' }, gb);
              svg('line', { x1: a, x2: a, y1: by + thick / 2 - 4, y2: by + thick / 2 + 4, 'class': 'c-errorbar' }, gb);
              svg('line', { x1: b, x2: b, y1: by + thick / 2 - 4, y2: by + thick / 2 + 4, 'class': 'c-errorbar' }, gb);
            }
            if (showVals) {
              var endX = Math.max(xv, isNum(s.hi) ? plot.x + clamp(xs.map(s.hi), 0, plot.w) : xv);
              ctx.text(g, endX + 5, by + thick / 2 + opts.fontSize * 0.35, xs.fmt(s.value), 'c-value-label' + hl.cls(s.on), 'start');
            }
            items.push({ x: xv, y: by + thick / 2, c: c, s: s, el: p, x0: x0, y0: by, w: w, hgt: thick, end: xv });
          });
        }
      });
      var X = function (v) { var m = xs.map(v); return plot.x + (isNum(m) ? clamp(m, 0, plot.w) : 0); };
      sums.forEach(function (sm) {
        var cc = cells.filter(function (c) { return c.group === sm.gv; });
        var on = cc.some(function (c) { return c.on || c.list.some(function (s) { return s.on && hl.on; }); });
        var cy = sm.top + inner / 2;
        if (lay.stacked) ctx.text(g, plot.x, sm.top - 4, sm.label, 'c-cat-label c-summary-label' + hl.cls(on), 'start');
        else ctx.text(g, lay.labelW, cy + opts.fontSize * 0.35, sm.label, 'c-cat-label c-summary-label' + hl.cls(on), 'end');
        var vals2 = [];
        cc.forEach(function (c) {
          if (stacked) vals2.push({ v: c.total, slot: DEF_SLOT });
          else c.list.forEach(function (s) { vals2.push({ v: s.value, slot: slots[s.name] }); });
        });
        summaryRow(ctx, marks, X, cy, vals2, !stacked && segNames.length > 1, hl.cls(on));
        var vs = vals2.map(function (o) { return o.v; }).filter(isNum);
        sm.cy = cy;
        items.push({ x: vs.length ? X(median(vs)) : plot.x, y: cy, sum: sm, cc: cc, vs: vs, x0: plot.x, y0: sm.top, w: plot.w, hgt: inner, c: { label: sm.label } });
      });
      drawRefs(ctx, svg('g', { 'class': 'c-annotations' }, g), refList(spec), plot, xs, null, { valueIsX: true, lane: laneY, laneFix: LL.fixed });
      // group headers last: their halo keeps a reference line from running through the text
      heads.forEach(function (hd) { drawGroupHead(ctx, g, hd, plot.x + plot.w); });
      ctx.plotBounds = plot;
    } else {
      // vertical columns
      var ys = makeScale(vax, vals, plotHeight(ctx, W), { zero: true });
      var yLines = yTitleLines(ctx, vax, plotHeight(ctx, W));
      var left = yTickWidth(ctx, ys) + Math.max(opts.ticks === 'out' ? opts.tickLength : 0, 0) + 8 + sideTitleW(yLines);
      var plotV = { x: left, y: (yLines.length && opts.yTitle !== 'side') ? topPad(yLines.length) + (showVals || showTotals ? 8 : 0) : 14, w: Math.max(60, W - left - 8), h: plotHeight(ctx, W) };
      var cax = spec[categoryAxisName(spec)] || {};
      var cLines = cax.label ? titleLines(ctx, axisTitle(cax), axisNote(cax), W - 4) : [];
      var Hv = plotV.y + plotV.h + bottomPad(cLines.length);
      resizeSvg(ctx, Hv); ctx.height = Hv;
      var gv2 = svg('g', null, ctx.svg);
      plotFrame(ctx, gv2, plotV);
      drawYAxis(ctx, gv2, ys, plotV, { grid: gm !== 'none', lines: yLines });
      drawZones(ctx, gv2, plotV, null, ys, {});
      var bandW = plotV.w / cats.length;
      // category axis
      var cg = svg('g', { 'class': 'c-axis c-axis-x' }, gv2);
      if (opts.frame !== 'none') svg('line', { x1: plotV.x, x2: plotV.x + plotV.w, y1: plotV.y + plotV.h, y2: plotV.y + plotV.h, 'class': 'c-domain' }, cg);
      cells.forEach(function (c, i) { ctx.text(cg, plotV.x + bandW * (i + 0.5), plotV.y + plotV.h + opts.fontSize + 6, c.label, 'c-cat-label' + c.labelCls, 'middle'); });
      if (cLines.length) axisTitleX(ctx, cg, cLines, plotV.y + plotV.h + opts.fontSize * 2 + 14, plotV);
      var marksV = svg('g', { 'class': 'c-marks' }, gv2);
      var baseY = plotV.y + plotV.h - clamp(ys.map(ys.type === 'linear' ? 0 : ys.inv(ys.lo)), 0, plotV.h);
      cells.forEach(function (c, i) {
        var groupW = stacked ? thick : perCat * (thick + 2) - 2;
        var bx0 = plotV.x + bandW * i + (bandW - groupW) / 2;
        c.cx = bx0 + groupW / 2;
        if (stacked) {
          var acc = 0, segs = c.list.filter(function (s) { return isNum(s.value) && s.value > 0; });
          segs.forEach(function (s, k) {
            var y0 = plotV.y + plotV.h - ys.map(acc), y1 = plotV.y + plotV.h - ys.map(acc + s.value);
            var last = k === segs.length - 1, hh = Math.max(0, y0 - y1 - (last ? 0 : 2));
            var p = svg('path', { d: last ? barPath(bx0, y0 - hh, thick, hh, 'up') : 'M' + bx0 + ',' + (y0 - hh) + 'h' + thick + 'v' + hh + 'h' + (-thick) + 'Z', 'class': 'c-bar c-mark c-s' + slots[s.name] + hl.cls(s.on) }, marksV);
            items.push({ x: bx0 + thick / 2, y: (y0 + y1) / 2, c: c, s: s, el: p, x0: bx0, y0: y1, w: thick, hgt: y0 - y1, end: y1 });
            acc += s.value;
          });
          c.end = plotV.y + plotV.h - ys.map(acc);
          if (showTotals && isNum(c.total)) ctx.text(gv2, bx0 + thick / 2, plotV.y + plotV.h - ys.map(acc) - 6, xs_fmt(ys, c.total), 'c-value-label' + c.labelCls, 'middle');
        } else {
          c.list.forEach(function (s, k) {
            if (!isNum(s.value)) return;
            var x = bx0 + k * (thick + 2), yv = plotV.y + plotV.h - clamp(ys.map(s.value), 0, plotV.h);
            var y0 = Math.min(baseY, yv), hh = Math.abs(baseY - yv);
            var gb = hl.on ? svg('g', { 'class': 'c-bar-g' + hl.cls(s.on) }, marksV) : marksV;
            var p = svg('path', { d: barPath(x, y0, thick, Math.max(hh, 0.5), 'up'), 'class': 'c-bar c-mark c-s' + slots[s.name] }, gb);
            if (isNum(s.lo) && isNum(s.hi)) {
              var a = plotV.y + plotV.h - clamp(ys.map(s.lo), 0, plotV.h), b = plotV.y + plotV.h - clamp(ys.map(s.hi), 0, plotV.h);
              svg('line', { x1: x + thick / 2, x2: x + thick / 2, y1: a, y2: b, 'class': 'c-errorbar' }, gb);
              svg('line', { x1: x + thick / 2 - 4, x2: x + thick / 2 + 4, y1: a, y2: a, 'class': 'c-errorbar' }, gb);
              svg('line', { x1: x + thick / 2 - 4, x2: x + thick / 2 + 4, y1: b, y2: b, 'class': 'c-errorbar' }, gb);
            }
            if (showVals && (perCat === 1 || ctx.measure(xs_fmt(ys, s.value), 'c-value-label') <= thick + 2)) {
              var topY = Math.min(yv, isNum(s.hi) ? plotV.y + plotV.h - clamp(ys.map(s.hi), 0, plotV.h) : yv);
              ctx.text(gv2, x + thick / 2, topY - 5, xs_fmt(ys, s.value), 'c-value-label' + hl.cls(s.on), 'middle');
            }
            items.push({ x: x + thick / 2, y: yv, c: c, s: s, el: p, x0: x, y0: y0, w: thick, hgt: hh, end: yv });
          });
        }
      });
      drawRefs(ctx, svg('g', { 'class': 'c-annotations' }, gv2), refList(spec), plotV, null, ys, {});
      ctx.plotBounds = plotV;
    }
    var segRaw = wideStack ? function (n) { return [n].concat(stack.filter(function (c) { return dispName(spec, c) === n; })); } : (stack || sc) ? rawOf(spec, rows.all, stack || sc) : function (n) { return [n]; };
    if (segNames.length > 1) segNames.forEach(function (n) { legendItem(ctx, 'rect', slots[n], n, '', hl.on && hl.hits.series ? hl.legendCls(hl.is('series', segRaw(n))) : ''); });
    highlightLegend(ctx, 'rect', hlSlot(segNames, slots), '');
    // callouts: label (category) and optionally series (a bar of a group or a stack segment)
    ctx.locate = function (c) {
      var key = c.label !== undefined ? String(c.label) : null;
      if (key === null) return null;
      var hits = items.filter(function (it) { return it.s && (String(it.c.cat) === key || it.c.label === key) && (c.group === undefined || !gc || String(it.c.group) === String(c.group) || dispName(spec, it.c.group) === String(c.group)); });
      if (!hits.length) {
        var sm = items.filter(function (it) { return it.sum && (String(it.sum.gv) === key || dispName(spec, it.sum.gv) === key || it.cc.some(function (q) { return String(q.cat) === key || q.label === key; })); })[0];
        return sm ? { x: sm.x, y: sm.y } : null;
      }
      var it = hits[0];
      if (c.series !== undefined) it = hits.filter(function (q) { return String(q.s.key) === String(c.series) || q.s.name === String(c.series); })[0];
      if (!it) return null;
      var whole = stacked && c.series === undefined;
      if (orient === 'h') return { x: whole ? it.c.end : it.end, y: it.y0 + it.hgt / 2, ring: false };
      return { x: whole ? it.c.cx : it.x, y: whole ? it.c.end : it.end, ring: false };
    };
    bindHover(ctx, items.map(function (it) {
      return { x: it.x, y: it.y, hit: function (p) {
        var inX = p.x >= it.x0 - 3 && p.x <= it.x0 + Math.max(it.w, 6) + 3, inY = p.y >= it.y0 - 3 && p.y <= it.y0 + Math.max(it.hgt, 6) + 3;
        return inX && inY ? 0 : Infinity;
      }, show: function (hl2) {
        if (it.sum) {
          svg('rect', { x: 0, y: it.y0, width: ctx.width, height: it.hgt, 'class': 'c-row-highlight' }, hl2);
          tipShow(ctx, it.x, it.y, [{ value: fmtNum(it.cc.length, 0), label: 'bars (all in the data table)' },
            { value: fmtVal(vax, Math.min.apply(null, it.vs)) + ' to ' + fmtVal(vax, Math.max.apply(null, it.vs)), label: 'range' },
            { value: fmtVal(vax, median(it.vs)), label: 'median' }], dispName(spec, it.sum.gv));
          return;
        }
        svg('rect', { x: it.x0 - 1, y: it.y0 - 1, width: Math.max(it.w, 1) + 2, height: Math.max(it.hgt, 1) + 2, 'class': 'c-mark-highlight' }, hl2);
        var tr = [{ kind: 'rect', slot: slots[it.s.name], value: fmtVal(vax, it.s.value), label: segNames.length > 1 ? it.s.name : richText(vax.label || '') }];
        if (isNum(it.s.lo) && isNum(it.s.hi)) tr.push({ value: fmtVal(vax, it.s.lo) + ' to ' + fmtVal(vax, it.s.hi), label: 'interval' });
        if (stacked && isNum(it.c.total)) tr.push({ value: fmtVal(vax, it.c.total), label: 'total' });
        tipShow(ctx, it.x, it.y, tr, it.c.label);
      } };
    }), { maxDist: 0.5 });
  };
  function xs_fmt(sc, v) { return sc.fmt(v); }
  function fmtVal(ax, v) {
    if (!isNum(v)) return '';
    if (ax && ax.scale === 'pow2') return '2^' + expText(v, 2);
    if (ax && isNum(ax.decimals)) return (ax.unit === '$' ? '$' : '') + fmtNum(v, ax.decimals);
    return ax && ax.unit === '$' ? money(v) : cellText(v);
  }
  /* $ amounts: cents from $1 up, three significant digits below */
  function money(v) {
    v = parseFloat(v.toPrecision(12));
    var a = Math.abs(v);
    return '$' + (a >= 1 ? fmtNum(v, 2) : a === 0 ? '0' : fmtNum(v, Math.min(4, Math.max(2, 2 - Math.floor(Math.log10(a))))));
  }

  // ------------------------------------------------------------------ strip
  R.strip = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var cc = rc.category, vc = rc.value, sc = rc.series;
    var vax = spec[valueAxisName(spec)] || {};
    var cats = uniq(rows.map(function (r) { return r[cc]; }));
    var names = sc ? uniq(rows.all.map(function (r) { return dispName(spec, r[sc]); })) : [];
    var slots = colorSlots(spec, names);
    var labels = cats.map(function (c) { return dispName(spec, c); });
    var lay = rowLayout(ctx, labels, [null], { rowH: 30 });
    var W = ctx.width;
    var vals = rows.map(function (r) { return r[vc]; }).filter(isNum);
    refList(spec).forEach(function (r) { if (isNum(r.value)) vals.push(r.value); });
    vals = vals.concat(zoneValues(spec, 'value'), zoneValues(spec, 'x'));
    var plot = { x: lay.labelW + 6, y: 6, w: Math.max(80, W - lay.labelW - 14), h: 0 };
    var xs = makeScale(vax, vals, plot.w, { horizontal: true });
    var LL = laneLayout(ctx, spec, plot, xs), lane = LL.h;
    var SL = stackedLabels(ctx, lay, labels), rowTops = [], accY = plot.y + lane;
    cats.forEach(function (c, i) { rowTops[i] = accY; accY += lay.rowH + SL.extra(i); });
    plot.h = accY - plot.y + 2;
    var xNote = axisNote(vax), xLines = titleLines(ctx, axisTitle(vax), xNote, W - 4).length;
    var H = plot.y + plot.h + bottomPad(xLines);
    resizeSvg(ctx, H); ctx.height = H;
    var g = svg('g', null, ctx.svg), gm = gridMode();
    plotFrame(ctx, g, plot);
    drawXAxis(ctx, g, xs, plot, { grid: gm !== 'none', title: axisTitle(vax), note: xNote });
    var laneY = lane ? plot.y + lane - 6 : undefined;
    drawZones(ctx, g, plot, xs, null, { valueIsX: true, lane: laneY, laneFix: LL.fixed });
    var anyCat = hl.on && cats.some(function (c, i) { return hl.is('rows', [c, labels[i]]); });
    var marks = svg('g', { 'class': 'c-marks' }, g), items = [], idx = 0, rowsAt = [];
    cats.forEach(function (c, i) {
      var top = rowTops[i], inner = lay.rowH - (lay.stacked ? opts.fontSize + 2 : 0), off = (lay.stacked ? opts.fontSize + 2 : 0) + SL.extra(i);
      var cy = top + off + inner / 2;
      var catOn = hl.is('rows', [c, labels[i]]);
      if (lay.stacked) drawStackedLabel(ctx, g, plot.x, top + opts.fontSize, SL.lines[i], 'c-cat-label' + (anyCat ? hl.cls(catOn) : ''));
      else ctx.text(g, lay.labelW, cy + opts.fontSize * 0.35, labels[i], 'c-cat-label' + (anyCat ? hl.cls(catOn) : ''), 'end');
      var rr = rows.filter(function (r) { return r[cc] === c && isNum(r[vc]); });
      var jitter = Math.max(2, inner / 2 - 4);
      var gc2 = hl.on ? svg('g', { 'class': 'c-strip-row' }, marks) : marks;
      rr.forEach(function (r) {
        var slot = sc ? slots[dispName(spec, r[sc])] : DEF_SLOT;
        var on = hl.match({ rows: [c, labels[i]], series: sc ? [r[sc], dispName(spec, r[sc])] : null });
        var x = plot.x + clamp(xs.map(r[vc]), 0, plot.w), y = cy + (hashf(idx++) * 2 - 1) * jitter;
        marker(gc2, slot, x, y, 2.8, 'c-dot c-strip-dot c-mark c-s' + slot + hl.cls(on), !sc || names.length < 2);
        items.push({ x: x, y: y, r: r, cat: labels[i], slot: slot });
      });
      var med = median(rr.map(function (r) { return r[vc]; }));
      rowsAt.push({ c: c, label: labels[i], cy: cy, med: med });
      if (isNum(med)) { var mx = plot.x + xs.map(med); svg('line', { x1: mx, x2: mx, y1: cy - inner / 2 + 2, y2: cy + inner / 2 - 2, 'class': 'c-median' + (anyCat ? hl.cls(catOn) : '') }, marks); }
    });
    if (refList(spec).length) drawRefs(ctx, svg('g', { 'class': 'c-annotations' }, g), refList(spec), plot, xs, null, { valueIsX: true, lane: laneY, laneFix: LL.fixed });
    var serRaw = sc ? rawOf(spec, rows.all, sc) : null;
    if (sc && names.length > 1) names.forEach(function (n) { legendItem(ctx, 'dot', slots[n], n, shapeCls(slots[n]), hl.on && hl.hits.series ? hl.legendCls(hl.is('series', serRaw(n))) : ''); });
    legendItem(ctx, 'median', null, 'median');
    highlightLegend(ctx, 'dot', sc ? hlSlot(names, slots) : DEF_SLOT, '');
    ctx.plotBounds = plot;
    // callouts: label (category) and value (default: the category's median)
    ctx.locate = function (c) {
      var key = c.label !== undefined ? String(c.label) : null;
      var ra = rowsAt.filter(function (q) { return String(q.c) === key || q.label === key; })[0];
      if (!ra) return null;
      var v = isNum(c.value) ? c.value : isNum(c.x) ? c.x : ra.med;
      return isNum(v) ? { x: plot.x + clamp(xs.map(v), 0, plot.w), y: ra.cy } : null;
    };
    bindHover(ctx, items.map(function (it) {
      return { x: it.x, y: it.y, show: function (hl) {
        svg('circle', { cx: it.x, cy: it.y, r: 5, 'class': 'c-hover-dot c-s' + it.slot }, hl);
        var rr = rows.filter(function (r) { return dispName(spec, r[cc]) === it.cat; });
        var tr = [{ kind: 'dot', slot: it.slot, value: xs.fmt(it.r[vc]), label: richText(vax.label || vc) },
          { value: richText(xs.fmt(median(rr.map(function (r) { return r[vc]; })))), label: 'median of ' + rr.length }];
        tipShow(ctx, it.x, it.y, tr, it.cat);
      } };
    }), { maxDist: 24 });
  };

  // ------------------------------------------------------------------ timeline
  R.timeline = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var lc = rc.label, sc0 = rc.start, ec = rc.end, gc = rc.group, nc = rc.note;
    var its = rows.filter(function (r) { return isNum(toTime(r[sc0])); }).map(function (r) {
      var s = toTime(r[sc0]), e = toTime(r[ec]);
      return { r: r, s: s, e: isNum(e) && e >= s ? e : s, g: gc ? r[gc] : null };
    });
    var groups = gc ? uniq(its.map(function (i) { return i.g; })) : [null];
    var names = groups.map(function (gv) { return dispName(spec, gv); });
    var slots = colorSlots(spec, names);
    var W = ctx.width, fs = opts.fontSize;
    var perRow = its.length <= 30;
    // labels decide the layout: a label column, or header rows above the bars when too wide
    var labTexts = perRow ? its.map(function (i) { return dispName(spec, i.r[lc]); }) : names;
    var labW = 0;
    labTexts.forEach(function (l) { labW = Math.max(labW, ctx.measure(l, 'c-cat-label')); });
    var stackedLabels = labW > Math.min(W * 0.35, 220);
    var barLane = perRow ? opts.rowHeight : 12;
    var lanes = []; // {label, h, header}
    if (perRow) its.forEach(function (it, i) {
      if (stackedLabels) lanes.push({ label: labTexts[i], h: fs + 4, header: true });
      it.lane = lanes.length; lanes.push({ label: stackedLabels ? '' : labTexts[i], h: barLane });
    });
    else groups.forEach(function (gv) {
      if (stackedLabels) lanes.push({ label: dispName(spec, gv), h: fs + 8, header: true });
      var ends = [], start = lanes.length;
      its.filter(function (i) { return i.g === gv; }).sort(function (a, b) { return a.s - b.s; }).forEach(function (it) {
        var k = 0; while (k < ends.length && ends[k] > it.s) k++;
        ends[k] = it.e + 1; it.lane = start + k;
      });
      for (var k = 0; k < ends.length; k++) lanes.push({ label: (!stackedLabels && k === 0) ? dispName(spec, gv) : '', h: barLane });
    });
    var plot = { x: stackedLabels ? 0 : labW + 10, y: 4, w: 0, h: 0 };
    var yy = plot.y;
    lanes.forEach(function (l) { l.y = yy; yy += l.h; });
    plot.h = yy - plot.y + 4;
    plot.w = Math.max(80, W - plot.x - 8);
    var zt = [];
    (spec.zones || []).forEach(function (z) { if (z) [z.from, z.to].forEach(function (v) { if (isNum(toTime(v))) zt.push(toTime(v)); }); });
    refList(spec).forEach(function (r) { if ((r.kind === 'x' || r.kind === 'value') && isNum(toTime(r.value))) zt.push(toTime(r.value)); });
    var xs = makeScale({ scale: 'time' }, its.map(function (i) { return i.s; }).concat(its.map(function (i) { return i.e; }), zt), plot.w, {});
    var xLines = titleLines(ctx, axisTitle(spec.x) || 'UTC', axisNote(spec.x), W - 4).length;
    var H = plot.y + plot.h + bottomPad(xLines);
    resizeSvg(ctx, H); ctx.height = H;
    var g = svg('g', null, ctx.svg);
    drawXAxis(ctx, g, xs, plot, { grid: true, title: axisTitle(spec.x) || 'UTC', note: axisNote(spec.x) });
    drawZones(ctx, g, plot, xs, null, { valueIsX: true });
    var trefs = refList(spec).map(function (r) { return r.kind === 'value' || r.kind === 'x' ? { kind: 'x', value: toTime(r.value), label: r.label, style: r.style } : null; }).filter(Boolean);
    if (trefs.length) drawRefs(ctx, svg('g', { 'class': 'c-annotations' }, g), trefs, plot, xs, null, { valueIsX: true });
    var marks = svg('g', { 'class': 'c-marks' }, g), items = [];
    lanes.forEach(function (l) {
      if (!l.label) return;
      if (l.header) ctx.text(g, plot.x + 2, l.y + l.h - 4, l.label, perRow ? 'c-cat-label' : 'c-group-label', 'start');
      else ctx.text(g, plot.x - 6, l.y + l.h / 2 + fs * 0.35, l.label, 'c-cat-label', 'end');
    });
    its.forEach(function (it) {
      var l = lanes[it.lane];
      var bh = Math.min(perRow ? 12 : 9, l.h - 3);
      var x0 = plot.x + xs.map(it.s), x1 = plot.x + xs.map(it.e), w = Math.max(2, x1 - x0);
      var slot = slots[dispName(spec, it.g)];
      var on = hl.match({ rows: [it.r[lc], dispName(spec, it.r[lc])], groups: gc ? [it.g, dispName(spec, it.g)] : null });
      svg('rect', { x: x0, y: l.y + (l.h - bh) / 2, width: w, height: bh, rx: Math.min(2, isNum(opts.barRadius) ? Math.max(0, opts.barRadius) : 2), 'class': 'c-bar c-timeline-bar c-mark c-s' + slot + hl.cls(on) }, marks);
      items.push({ x: x0 + w / 2, y: l.y + l.h / 2, it: it, slot: slot, x0: x0, w: w, y0: l.y, hgt: l.h });
    });
    var grpRaw = gc ? rawOf(spec, its.map(function (i) { return i.r; }), gc) : null;
    if (gc && groups.length > 1) names.forEach(function (n) { legendItem(ctx, 'rect', slots[n], n, '', hl.on && hl.is('groups', grpRaw(n)) ? ' c-legend-hl' : ''); });
    if (hl.on && !gc) highlightLegend(ctx, 'rect', hlSlot(names, slots), '');
    ctx.plotBounds = plot;
    // callouts: label (a run: its bar's end, or x: a time on it) or x alone (a time)
    ctx.locate = function (c) {
      var key = c.label !== undefined ? String(c.label) : null;
      if (key !== null) {
        var o = items.filter(function (q) { return String(q.it.r[lc]) === key || dispName(spec, q.it.r[lc]) === key; })[0];
        if (!o) return null;
        var tx = c.x !== undefined && isNum(toTime(c.x)) ? plot.x + xs.map(c.x) : o.x0 + o.w;
        return { x: tx, y: o.y, ring: false };
      }
      return c.x !== undefined && isNum(toTime(c.x)) ? { x: plot.x + xs.map(c.x), rule: true } : null;
    };
    bindHover(ctx, items.map(function (o) {
      return { x: o.x, y: o.y, hit: function (p) { return (p.y >= o.y0 && p.y <= o.y0 + o.hgt && p.x >= o.x0 - 4 && p.x <= o.x0 + o.w + 4) ? Math.abs(p.x - o.x) / 1000 : Infinity; }, show: function (hl) {
        svg('rect', { x: o.x0 - 1, y: o.y0, width: o.w + 2, height: o.hgt, 'class': 'c-mark-highlight' }, hl);
        var r = o.it.r, mins = (o.it.e - o.it.s) / 60000;
        var tr = [{ kind: 'rect', slot: o.slot, value: fmtTime(o.it.s).slice(11, 16) + '\u2013' + fmtTime(o.it.e).slice(11, 16) + ' UTC', label: fmtTime(o.it.s).slice(0, 10) },
          { value: fmtNum(mins, mins < 10 ? 1 : 0) + ' min', label: 'duration' }];
        if (gc) tr.push({ value: dispName(spec, r[gc]), label: colLabel(spec, gc) });
        if (nc && r[nc]) tr.push({ value: String(r[nc]), label: '' });
        tipShow(ctx, o.x, o.y, tr, dispName(spec, r[lc]));
      } };
    }), { maxDist: 0.5 });
  };

  // ------------------------------------------------------------------ histogram
  R.histogram = function (ctx) {
    var spec = ctx.spec, rc = roleCols(spec), rows = ctx.rows, hl = ctx.hl;
    var loC = rc.bin_lo, hiC = rc.bin_hi, cC = rc.count, eC = rc.expected;
    var bins = rows.filter(function (r) { return isNum(r[loC]) && isNum(r[hiC]); }).sort(function (a, b) { return a[loC] - b[loC]; });
    var xv = [], yv = [0];
    bins.forEach(function (r) { xv.push(r[loC], r[hiC]); yv.push(r[cC]); if (eC) yv.push(r[eC]); });
    refList(spec).forEach(function (r) { if (r.kind === 'x') xv.push(r.value); if (r.kind === 'y') yv.push(r.value); });
    xv = xv.concat(zoneValues(spec, 'x'), zoneValues(spec, 'value')); yv = yv.concat(zoneValues(spec, 'y'));
    var W = ctx.width;
    var intCounts = bins.every(function (r) { return !isNum(r[cC]) || Number.isInteger(r[cC]); });
    var L = xyLayout(ctx, null, null, { plotH: plotHeight(ctx, W), xValues: xv, yValues: yv, zeroY: true, right: 10, yInteger: intCounts });
    var plot = L.plot, xs = L.xs, ys = L.ys;
    var H = plot.y + plot.h + bottomPad(L.xLines);
    resizeSvg(ctx, H); ctx.height = H;
    var g = svg('g', null, ctx.svg), gm = gridMode();
    plotFrame(ctx, g, plot);
    drawYAxis(ctx, g, ys, plot, { grid: gm !== 'none', lines: L.yLines });
    drawXAxis(ctx, g, xs, plot, { grid: gm === 'both', title: L.xTitle, note: L.xNote, dataExtent: extent(xv) });
    drawZones(ctx, g, plot, xs, ys, { valueIsX: true });
    var marks = svg('g', { 'class': 'c-marks' }, g), items = [];
    bins.forEach(function (r) {
      var x0 = plot.x + xs.map(r[loC]), x1 = plot.x + xs.map(r[hiC]), w = Math.max(1, x1 - x0 - 2);
      var y = plot.y + plot.h - ys.map(isNum(r[cC]) ? r[cC] : 0), hh = plot.y + plot.h - y;
      var hc = hl.on ? hl.cls(hl.inRange(r[loC], r[hiC])) : '';
      if (hh > 0) svg('path', { d: barPath(x0 + 1, y, w, hh, 'up'), 'class': 'c-bar c-hist-bar c-mark' + hc }, marks);
      else svg('line', { x1: x0 + 1, x2: x0 + 1 + w, y1: plot.y + plot.h, y2: plot.y + plot.h, 'class': 'c-zero-bin c-mark' + hc }, marks);
      items.push({ x: (x0 + x1) / 2, y: y, r: r, x0: x0, w: x1 - x0 });
    });
    if (eC) {
      var pts = [];
      bins.forEach(function (r) {
        if (!isNum(r[eC])) return;
        var y = plot.y + plot.h - ys.map(r[eC]);
        pts.push([plot.x + xs.map(r[loC]), y], [plot.x + xs.map(r[hiC]), y]);
      });
      var d = pts.map(function (p, i) { return (i === 0 ? 'M' : 'L') + p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join('');
      svg('path', { d: d, 'class': 'c-line c-expected c-mark' }, marks);
      legendItem(ctx, 'rect', null, spec.observed_label || 'Observed', 'c-hist-key');
      legendItem(ctx, 'line', null, spec.expected_label || 'Expected', 'c-expected');
    }
    var ann = svg('g', { 'class': 'c-annotations' }, g);
    drawRefs(ctx, ann, refList(spec), plot, xs, ys, {});
    drawAnnotations(ctx, ann, spec.annotations, plot, xs, ys);
    highlightLegend(ctx, 'rect', null, 'c-hist-key');
    ctx.plotBounds = plot;
    // callouts: x (the bin holding it, at the top of its bar) or x + y
    ctx.locate = function (c) {
      if (!isNum(c.x)) return null;
      if (isNum(c.y)) return { x: plot.x + xs.map(c.x), y: plot.y + plot.h - ys.map(c.y) };
      var b = bins.filter(function (r) { return c.x >= r[loC] && c.x <= r[hiC]; })[0];
      if (!b) return { x: plot.x + xs.map(c.x), rule: true };
      return { x: plot.x + xs.map((b[loC] + b[hiC]) / 2), y: plot.y + plot.h - ys.map(isNum(b[cC]) ? b[cC] : 0), ring: false };
    };
    bindHover(ctx, items.map(function (it) {
      return { x: it.x, y: it.y, hit: function (p) { return p.x >= it.x0 && p.x <= it.x0 + it.w ? 0 : Infinity; }, show: function (hl) {
        svg('rect', { x: it.x0, y: plot.y, width: it.w, height: plot.h, 'class': 'c-row-highlight' }, hl);
        var tr = [{ kind: 'rect', cls: 'c-hist-key', value: cellText(it.r[cC]), label: richText(spec.y && spec.y.label || cC) }];
        if (eC) tr.push({ kind: 'line', cls: 'c-expected', value: cellText(it.r[eC]), label: 'expected' });
        tipShow(ctx, it.x, it.y, tr, richText(xs.fmt(it.r[loC])) + ' to ' + richText(xs.fmt(it.r[hiC])));
      } };
    }), { maxDist: 0.5 });
  };

  // ------------------------------------------------------------------ data table
  function buildTable(fig, spec, rows) {
    if (opts.table === 'none') return;
    var old = fig.querySelector(':scope > .c-data');
    if (old) old.parentNode.removeChild(old);
    var det = document.createElement(opts.table === 'plain' ? 'div' : 'details');
    det.className = 'c-data';
    if (opts.table === 'open') det.open = true;
    if (det.tagName === 'DETAILS') h('summary', 'c-data-summary', det, opts.tableSummary);
    var hl = makeHighlight(spec), rc0 = roleCols(spec);
    var rowOn = hl.on ? function (r) {
      function ids(role) { var c = rc0[role]; return typeof c === 'string' ? [r[c], dispName(spec, r[c])] : []; }
      if (hl.range && spec.type === 'histogram') return r[rc0.bin_lo] >= hl.range[0] - 1e-9 && r[rc0.bin_hi] <= hl.range[1] + 1e-9;
      var ser = spec.type === 'bars' && typeof rc0.stack === 'string' ? ids('stack') : ids('series');
      return hl.is('rows', ids('label').concat(ids('category'))) || hl.is('groups', ids('group')) || hl.is('series', ser) || hl.is('facets', ids('facet'));
    } : null;
    var nHl = rowOn ? rows.filter(rowOn).length : 0;
    if (nHl && nHl < rows.length && opts.tableHighlightNote) h('p', 'c-data-note', det, opts.tableHighlightNote);
    var gcol = typeof rc0.group === 'string' ? rc0.group : null;
    var colp = gcol && (spec.type === 'interval_dots' || spec.type === 'bars') ? collapseSpec(spec, uniq(rows.map(function (r) { return r[gcol]; }))) : null;
    if (colp && opts.tableCollapseNote) h('p', 'c-data-note', det, opts.tableCollapseNote.replace('{groups}', colp.set.map(function (gv) { return dispName(spec, gv); }).join(', ')));
    var sc = h('div', 'c-scroll', det);
    var t = h('table', 'c-table c-data-table', sc);
    var cols = figColumns(spec);
    var thead = h('thead', null, t), tr = h('tr', null, thead);
    var numeric = cols.map(function (c) { return rows.some(function (r) { return isNum(r[c]); }) && rows.every(function (r) { return r[c] === null || r[c] === undefined || isNum(r[c]); }); });
    cols.forEach(function (c, i) {
      var th = h('th', numeric[i] ? 'c-num' : null, tr);
      var lab = colLabel(spec, c);
      var ax = (spec.x && spec.x.col === c) ? spec.x : (roleCols(spec).y === c || roleCols(spec).value === c) ? spec[valueAxisName(spec)] : null;
      if (ax && ax.scale === 'pow2') lab += ' (log2)';
      richNode(lab, th);
      th.setAttribute('scope', 'col');
    });
    var tb = h('tbody', null, t);
    rows.forEach(function (r) {
      var rr = h('tr', rowOn && nHl < rows.length && rowOn(r) ? 'c-row-hl' : null, tb);
      cols.forEach(function (c, i) { h('td', numeric[i] ? 'c-num' : null, rr, cellText(numeric[i] ? r[c] : dispName(spec, r[c]))); });
    });
    var cap = fig.querySelector('.c-fig-caption');
    var anchor = fig.querySelector('.c-chart');
    if (opts.tablePosition === 'end' || !anchor) fig.appendChild(det);
    else if (cap && opts.tablePosition === 'after-caption') cap.parentNode.insertBefore(det, cap.nextSibling);
    else {
      var after = anchor.nextElementSibling && anchor.nextElementSibling.classList.contains('c-fig-why') ? anchor.nextElementSibling : anchor;
      after.parentNode.insertBefore(det, after.nextSibling);
    }
  }

  // ------------------------------------------------------------------ render
  function linkGroup(spec) { return spec.link || ('x:' + ((spec.x && spec.x.col) || '')); }
  function showError(box, id, err) {
    while (box.firstChild) box.removeChild(box.firstChild);
    var d = h('div', 'c-chart-error', box);
    d.setAttribute('role', 'alert');
    d.textContent = 'Figure ' + id + ' could not be drawn: ' + (err && err.message ? err.message : String(err)) + '.';
    box.setAttribute('data-state', 'error');
  }
  function render(id) {
    var fig = document.querySelector('.c-figure[data-figure="' + cssEsc(id) + '"]');
    if (!fig) return false;
    var box = fig.querySelector('.c-chart');
    if (!box) return false;
    var spec = DATA.figures[id];
    var st = state[id] || (state[id] = {});
    try {
      if (!spec) throw new Error('no figure spec in the page data');
      if (!R[spec.type]) throw new Error('unknown figure type "' + spec.type + '"');
      var width = Math.floor(box.clientWidth);
      if (width < 40) return false; // hidden; ResizeObserver renders it when shown
      var rows = getRows(spec);
      var ctx = new Ctx(fig, box, spec);
      ctx.width = width; ctx.rows = rows;
      scaffold(ctx, width, 300);
      R[spec.type](ctx);
      try { placeLabels(ctx); } catch (e) { if (window.console && console.warn) console.warn('LabCharts: figure ' + id + ': labels: ' + (e && e.message)); }
      // never clip what was drawn (e.g. a second row of tick labels): grow the svg to its content
      try {
        ctx.measurer.setAttribute('display', 'none');
        var bb = ctx.svg.getBBox(), bottom = Math.ceil(bb.y + bb.height + 3);
        if (bottom > (ctx.height || 0)) { resizeSvg(ctx, bottom); ctx.height = bottom; }
      } catch (e) { /* not rendered */ }
      if (!ctx.legendEl.childNodes.length) ctx.legendEl.parentNode.removeChild(ctx.legendEl);
      st.width = width; st.ctx = ctx;
      if (!st.tableDone) { buildTable(fig, spec, rows); st.tableDone = true; }
      box.setAttribute('data-state', 'ok');
      registerCursor(id, spec, ctx);
      emit('render', { id: id, ok: true });
      return true;
    } catch (err) {
      showError(box, id, err);
      if (window.console && console.warn) console.warn('LabCharts: figure ' + id + ': ' + (err && err.message));
      emit('render', { id: id, ok: false, error: String(err && err.message || err) });
      return false;
    }
  }
  function cssEsc(s) { return String(s).replace(/["\\]/g, '\\$&'); }
  function registerCursor(id, spec, ctx) {
    Object.keys(cursorGroups).forEach(function (g) { cursorGroups[g] = cursorGroups[g].filter(function (e) { return e.id !== id; }); });
    if (!ctx.cursor) return;
    var g = linkGroup(spec);
    (cursorGroups[g] = cursorGroups[g] || []).push({ id: id, set: ctx.cursor });
  }
  function setCursor(x, o) {
    o = o || {};
    Object.keys(cursorGroups).forEach(function (g) {
      if (o.group && g !== o.group) return;
      cursorGroups[g].forEach(function (e) { if (e.id !== o.source) e.set(x); });
    });
    emit('cursor', { x: x, group: o.group || null, source: o.source || null });
  }
  function clearCursor(o) { setCursor(null, o); }
  function emit(name, detail) {
    try { document.dispatchEvent(new CustomEvent('labcharts:' + name, { detail: detail })); } catch (e) { /* old browsers */ }
  }
  function renderAll() {
    var ok = 0, fail = 0;
    Array.prototype.forEach.call(document.querySelectorAll('.c-figure[data-figure] .c-chart'), function (box) {
      var id = box.getAttribute('data-figure') || box.closest('.c-figure').getAttribute('data-figure');
      if (render(id)) ok++; else fail++;
    });
    return { ok: ok, failed: fail };
  }
  var ro = null, pending = {};
  function observe() {
    if (!('ResizeObserver' in window)) { window.addEventListener('resize', function () { renderAll(); }); return; }
    ro = new ResizeObserver(function (entries) {
      entries.forEach(function (e) {
        var box = e.target, id = box.getAttribute('data-figure');
        var w = Math.floor(box.clientWidth), st = state[id] || {};
        if (Math.abs((st.width || 0) - w) >= 2) pending[id] = true;
      });
      requestAnimationFrame(function () { Object.keys(pending).forEach(function (id) { delete pending[id]; render(id); }); });
    });
    Array.prototype.forEach.call(document.querySelectorAll('.c-figure[data-figure] .c-chart'), function (b) { ro.observe(b); });
  }
  function init(o) {
    opts = merge(DEFAULTS, o || {});
    opts.colorMap = merge(PROVIDER_SLOTS, opts.colorMap || {});
    opts.barThickness = Math.min(24, opts.barThickness);
    var el = document.getElementById('lab-data');
    if (el) {
      try { DATA = JSON.parse(el.textContent); } catch (e) { DATA = { datasets: {}, figures: {} }; if (console && console.warn) console.warn('LabCharts: page data unreadable'); }
    }
    document.documentElement.classList.add('c-charts-js');
    var res = renderAll();
    observe();
    var fontsReady = document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve();
    fontsReady.then(function () {
      if (document.fonts && document.fonts.size) res = renderAll(); // text widths changed
    }, function () {}).then(function () { readyResolve(res); emit('ready', res); });
    if (document.fonts && document.fonts.addEventListener) {
      document.fonts.addEventListener('loadingdone', function () { renderAll(); });
    }
    return api;
  }

  var api = {
    version: '1.0',
    init: init,
    renderAll: renderAll,
    render: render,
    setCursor: setCursor,
    clearCursor: clearCursor,
    on: function (name, fn) { var f = function (e) { fn(e.detail, e); }; document.addEventListener('labcharts:' + name, f); listeners.push([name, f]); return function () { document.removeEventListener('labcharts:' + name, f); }; },
    spec: function (id) { return DATA.figures[id]; },
    rows: function (id) { var s = DATA.figures[id]; return s ? getRows(s) : []; },
    figures: function () { return Object.keys(DATA.figures); },
    options: function () { return clone(opts); },
    format: { number: fmtNum, cell: cellText, time: fmtTime, rich: rich },
    ready: ready
  };
  window.LabCharts = api;
})();
