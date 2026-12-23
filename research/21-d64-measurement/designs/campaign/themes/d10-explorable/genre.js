/* d10 explorable genre script: a scrubber for every group of linked time-series figures.

   transform.py gathers the time-series figures of one link group and section into a
   div.x-lead[data-group][data-figures]. Here each lead gets, at its head, a range input over the
   x values of its figures' own rows, an output with the value, and a readout. Moving the
   scrubber sets the charts' cursor through LabCharts.setCursor for the link group; hovering or
   keying through a chart moves the scrubber (LabCharts 'hover'). The readout copies, for each
   figure, the library's own tooltip at the cursor (its title and rows), so it shows only values
   of the data row under the cursor, formatted by the library. Leads of the same link group stay
   in step. The page opens with every cursor at the end of its run; nothing needs touching. */
const D = document;
const LC = window.LabCharts;
const leads = Array.prototype.slice.call(D.querySelectorAll('.x-lead[data-figures]'));

function xColOf(spec) {
  return (spec.roles && typeof spec.roles.x === 'string' && spec.roles.x) || (spec.x && spec.x.col) || null;
}
function nearestIndex(xs, x) {
  let lo = 0, hi = xs.length - 1;
  if (!xs.length) return -1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (xs[m] < x) lo = m; else hi = m; }
  return Math.abs(xs[lo] - x) <= Math.abs(xs[hi] - x) ? lo : hi;
}
function richInto(el, str) {
  el.textContent = '';
  const segs = LC.format.rich ? LC.format.rich(str) : [{ t: String(str) }];
  segs.forEach(function (s) {
    if (s.sup) { const sup = D.createElement('sup'); sup.textContent = s.t; el.appendChild(sup); }
    else el.appendChild(D.createTextNode(s.t));
  });
}

if (LC && leads.length) {
  const groups = {};          // link group -> {chosen, leads: []}
  let uid = 0;

  /* A figure with no `link` in its spec is linked by its x column ("x:minute"), which joins
     runs in different sections. Each such lead gets a link group of its own, so its scrubber
     replays only its own figures; the figures are redrawn once to take the new group. */
  const implicit = {};
  leads.forEach(function (lead) {
    const g = lead.getAttribute('data-group') || '';
    if (g.indexOf('x:') === 0) implicit[g] = (implicit[g] || 0) + 1;
  });
  leads.forEach(function (lead, i) {
    const g = lead.getAttribute('data-group') || '';
    if (!(implicit[g] > 1)) return;
    const own = 'd10-lead-' + (i + 1);
    lead.setAttribute('data-group', own);
    (lead.getAttribute('data-figures') || '').split(/\s+/).filter(Boolean).forEach(function (id) {
      const spec = LC.spec(id);
      if (spec && !spec.link) { spec.link = own; LC.render(id); }
    });
  });

  leads.forEach(function (lead) {
    const ids = (lead.getAttribute('data-figures') || '').split(/\s+/).filter(Boolean);
    const group = lead.getAttribute('data-group');
    const figs = ids.map(function (id) {
      return { id: id, el: lead.querySelector('.c-figure[data-figure="' + id + '"]'), spec: LC.spec(id) };
    }).filter(function (f) { return f.el && f.spec; });
    if (!figs.length) return;
    // the scrubber's values: every x of the lead's figures' own rows
    const set = {};
    figs.forEach(function (f) {
      const xc = xColOf(f.spec);
      LC.rows(f.id).forEach(function (r) { const v = r[xc]; if (typeof v === 'number' && isFinite(v)) set[v] = v; });
    });
    const xs = Object.keys(set).map(function (k) { return set[k]; }).sort(function (a, b) { return a - b; });
    if (!xs.length) return;
    const n = ++uid;
    const xLabel = (figs[0].spec.x && figs[0].spec.x.label) || xColOf(figs[0].spec) || '';

    const scrub = D.createElement('div');
    scrub.className = 'x-scrub';
    const label = D.createElement('label');
    label.htmlFor = 'x-scrub-' + n;
    richInto(label, xLabel);
    const input = D.createElement('input');
    input.type = 'range';
    input.id = 'x-scrub-' + n;
    input.min = '0';
    input.max = String(xs.length - 1);
    input.step = '1';
    input.value = String(xs.length - 1);
    const out = D.createElement('output');
    out.htmlFor = input.id;
    scrub.appendChild(label); scrub.appendChild(input); scrub.appendChild(out);
    const ro = D.createElement('dl');
    ro.className = 'x-readout';
    ro.setAttribute('aria-live', 'polite');
    const cells = figs.map(function (f) {
      const div = D.createElement('div');
      const dt = D.createElement('dt');
      const dd = D.createElement('dd');
      div.appendChild(dt); div.appendChild(dd); ro.appendChild(div);
      return { f: f, dt: dt, dd: dd, label: f.el.getAttribute('data-label') || f.id };
    });
    lead.insertBefore(ro, lead.firstChild);
    lead.insertBefore(scrub, ro);

    const L = { lead: lead, group: group, figs: figs, xs: xs, input: input, out: out, cells: cells, xLabel: xLabel };
    (groups[group] = groups[group] || { chosen: null, leads: [], hovering: false }).leads.push(L);

    input.addEventListener('input', function () {
      const x = xs[+input.value];
      const g = groups[group];
      g.chosen = x;
      LC.setCursor(x, { group: group });
      g.leads.forEach(function (l) { show(l, x); });
      refreshSoon(group);
    });
  });

  function show(l, x) {
    const i = nearestIndex(l.xs, x);
    if (i < 0) return;
    l.input.value = String(i);
    const v = LC.format.cell(l.xs[i]);
    l.out.textContent = v;
    l.input.setAttribute('aria-valuetext', l.xLabel.replace(/\^/g, '') + ' ' + v);
  }

  // the readout: each figure's own tooltip at the cursor (title + rows), copied
  function refresh(group) {
    const g = groups[group];
    if (!g) return;
    g.leads.forEach(function (l) {
      l.cells.forEach(function (c) {
        const tip = c.f.el.querySelector('.c-chart .c-tip');
        c.dt.textContent = c.label;
        c.dd.textContent = '';
        if (!tip || tip.hidden) { c.dd.textContent = '–'; return; }
        const title = tip.querySelector('.c-tip-title');
        if (title) {
          const t = D.createElement('span');
          t.className = 'x-ro-sub';
          t.innerHTML = title.innerHTML;
          c.dt.appendChild(D.createTextNode(', '));
          while (t.firstChild) c.dt.appendChild(t.firstChild);
        }
        tip.querySelectorAll('.c-tip-row').forEach(function (row, k) {
          const line = D.createElement('span');
          line.className = 'x-ro-row';
          const key = row.querySelector('.c-key');
          if (key) line.appendChild(key.cloneNode(true));
          const val = row.querySelector('.c-tip-value');
          const lab = row.querySelector('.c-tip-label');
          if (val) { const s = D.createElement('span'); s.className = 'x-ro-v'; s.innerHTML = val.innerHTML; line.appendChild(s); }
          if (lab) { const s = D.createElement('span'); s.className = 'x-ro-k'; s.innerHTML = ' ' + lab.innerHTML; line.appendChild(s); }
          c.dd.appendChild(line);
        });
      });
    });
  }
  const pending = {};
  function refreshSoon(group) {
    if (pending[group]) return;
    pending[group] = true;
    requestAnimationFrame(function () { pending[group] = false; refresh(group); });
  }
  function restore(group) {
    const g = groups[group];
    if (!g || g.chosen === null) return;
    LC.setCursor(g.chosen, { group: group });
    g.leads.forEach(function (l) { show(l, g.chosen); });
    refreshSoon(group);
  }

  // a chart hovered or keyed through moves the scrubbers of its group
  LC.on('hover', function (d) {
    const g = d && groups[d.group];
    if (!g) return;
    g.hovering = true;
    g.leads.forEach(function (l) { show(l, d.x); });
    refreshSoon(d.group);
  });
  LC.on('leave', function (d) {
    Object.keys(groups).forEach(function (k) {
      const g = groups[k];
      if (!g.leads.some(function (l) { return l.figs.some(function (f) { return f.id === d.id; }); })) return;
      g.hovering = false;
      setTimeout(function () { if (!g.hovering) restore(k); }, 0);
    });
  });
  // a redraw (resize, fonts) clears a chart's cursor: put it back
  const redraw = {};
  LC.on('render', function (d) {
    Object.keys(groups).forEach(function (k) {
      if (!groups[k].leads.some(function (l) { return l.figs.some(function (f) { return f.id === d.id; }); })) return;
      if (redraw[k]) return;
      redraw[k] = true;
      requestAnimationFrame(function () { redraw[k] = false; if (!groups[k].hovering) restore(k); });
    });
  });

  // open at the end of every run
  Object.keys(groups).forEach(function (k) {
    const g = groups[k];
    g.chosen = g.leads.reduce(function (m, l) { return Math.max(m, l.xs[l.xs.length - 1]); }, -Infinity);
    g.leads.forEach(function (l) { show(l, g.chosen); });
  });
  LC.ready.then(function () { Object.keys(groups).forEach(restore); });
}
