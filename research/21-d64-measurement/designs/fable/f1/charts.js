{
  const DATA = /*DATA*/null;
  const NS = "http://www.w3.org/2000/svg";
  const MINUS = "−";

  const el = (name, attrs, parent) => {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  // text with ^{...} superscripts
  const text = (parent, x, y, str, attrs) => {
    const t = el("text", Object.assign({ x, y }, attrs || {}), parent);
    const parts = String(str).split(/\^\{([^}]*)\}/);
    if (parts.length === 1) { t.textContent = str; return t; }
    let up = false;
    parts.forEach((p, i) => {
      if (p === "") { return; }
      const sp = el("tspan", {}, t);
      sp.textContent = p;
      if (i % 2 === 1) { sp.setAttribute("dy", "-5"); sp.setAttribute("font-size", "12"); up = true; }
      else if (up) { sp.setAttribute("dy", "5"); up = false; }
    });
    return t;
  };
  const lin = (d0, d1, r0, r1) => (v) => r0 + (v - d0) / (d1 - d0) * (r1 - r0);
  const logs = (d0, d1, r0, r1) => (v) => r0 + (Math.log(v) - Math.log(d0)) / (Math.log(d1) - Math.log(d0)) * (r1 - r0);
  const fmtN = (v, d) => {
    let s = v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
    return s.replace("-", MINUS);
  };
  const path = (pts) => pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join("");
  const step = (pts) => {
    let d = "";
    pts.forEach((p, i) => { d += i ? "H" + p[0].toFixed(1) + "V" + p[1].toFixed(1) : "M" + p[0].toFixed(1) + " " + p[1].toFixed(1); });
    return d;
  };

  const frame = (host, W, H, label) => {
    host.textContent = "";
    return el("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": label }, host);
  };
  // axes: bottom x with ticks and title; left y with ticks and gridlines; y title at top-left
  const xAxis = (svg, sx, ticks, f, y, x0, x1, title, grid, y0) => {
    el("line", { class: "ax", x1: x0, x2: x1, y1: y, y2: y }, svg);
    ticks.forEach((t) => {
      const x = sx(t);
      if (grid) el("line", { class: "gr", x1: x, x2: x, y1: y0, y2: y }, svg);
      el("line", { class: "ax", x1: x, x2: x, y1: y, y2: y + 4 }, svg);
      text(svg, x, y + 18, f(t), { "text-anchor": "middle", class: "mut" });
    });
    if (title) text(svg, (x0 + x1) / 2, y + 38, title, { "text-anchor": "middle", class: "ttl" });
  };
  const yAxis = (svg, sy, ticks, f, x0, x1, title, ytop) => {
    ticks.forEach((t) => {
      const y = sy(t);
      el("line", { class: "gr", x1: x0, x2: x1, y1: y, y2: y }, svg);
      text(svg, x0 - 7, y + 4, f(t), { "text-anchor": "end", class: "mut" });
    });
    if (title) text(svg, 0, ytop - 14, title, { class: "ttl" });
  };
  const dot = (svg, x, y, cls) => el("circle", { cx: x, cy: y, r: /ring/.test(cls) ? 4.5 : 5.5, class: cls }, svg);
  const whiskerH = (svg, x0, x1, y, cls) => { el("line", { class: cls, x1: x0, x2: x1, y1: y, y2: y }, svg); };
  const whiskerV = (svg, x, y0, y1, cls) => { el("line", { class: cls, x1: x, x2: x, y1: y0, y2: y1 }, svg); };
  const key = (svg, x, y, cls, label) => {
    dot(svg, x + 5, y - 4, cls);
    const t = text(svg, x + 15, y, label);
    return x + 15 + t.getComputedTextLength() + 18;
  };
  const lineKey = (svg, x, y, cls, label) => {
    el("line", { class: cls, x1: x, x2: x + 18, y1: y - 4, y2: y - 4 }, svg);
    const t = text(svg, x + 24, y, label);
    return x + 24 + t.getComputedTextLength() + 18;
  };
  const bandKey = (svg, x, y, label) => {
    el("rect", { class: "band", x, y: y - 10, width: 18, height: 12 }, svg);
    const t = text(svg, x + 24, y, label);
    return x + 24 + t.getComputedTextLength() + 18;
  };

  // ---------------------------------------------------------------- horizontal dot-and-interval rows
  // rows: {label, v, lo, hi, cls, header, n}
  const rowsChart = (host, W, rows, o) => {
    const rh = o.rh || 24, mt = o.mt || 30, mb = 46;
    const narrow = W < 520;
    const ml = o.ml ? (narrow ? o.mlNarrow || o.ml : o.ml) : 150;
    const mr = o.ncol ? 62 : 14;
    const H = mt + rows.length * rh + mb;
    const svg = frame(host, W, H, o.label);
    const x0 = ml, x1 = W - mr, yb = mt + rows.length * rh;
    const sx = lin(o.dom[0], o.dom[1], x0, x1);
    const clamp = (v) => Math.max(o.dom[0], Math.min(o.dom[1], v));
    if (o.band) {
      el("rect", { class: "band", x: sx(o.band[0]), y: mt, width: sx(o.band[1]) - sx(o.band[0]), height: rows.length * rh }, svg);
    }
    const ticks = narrow && o.ticksNarrow ? o.ticksNarrow : o.ticks;
    xAxis(svg, sx, ticks, o.fmt, yb, x0, x1, o.title, true, mt);
    if (o.ref !== undefined) el("line", { class: "ref", x1: sx(o.ref), x2: sx(o.ref), y1: mt, y2: yb }, svg);
    if (o.tick !== undefined) el("line", { class: "ln2", x1: sx(o.tick), x2: sx(o.tick), y1: mt, y2: yb }, svg);
    if (o.ncol) text(svg, W, mt - 10, o.ncol, { "text-anchor": "end", class: "ttl" });
    rows.forEach((r, i) => {
      const y = mt + i * rh + rh / 2;
      if (r.header) { text(svg, 0, y + 4, r.label, { class: "hd" }); return; }
      text(svg, r.indent === false ? 0 : 10, y + 4, r.label, r.bold ? { class: "hd" } : {});
      if (r.text) { text(svg, x0 + 6, y + 4, r.text, { class: "mut" }); return; }
      const open = r.cls === "ring" || r.cls === "ring2";
      const wcls = (r.cls === "dot2" || r.cls === "ring2") ? "wh2" : "wh";
      if (r.lo !== null && r.lo !== undefined && r.lo !== r.hi) whiskerH(svg, sx(clamp(r.lo)), sx(clamp(r.hi)), y, wcls);
      (r.vs || [r.v]).forEach((v) => dot(svg, sx(clamp(v)), y, r.cls || "dot"));
      if (r.n !== undefined) text(svg, W, y + 4, fmtN(r.n, 0), { "text-anchor": "end", class: "mut" });
      void open;
    });
    return { svg, sx, x0, x1, mt, yb };
  };

  // ---------------------------------------------------------------- figures
  const FIG = {};

  FIG["f-kernel"] = (host, W) => {
    const rows = [];
    let last = null;
    DATA.kernel.forEach((r) => {
      if (r.group !== last) { rows.push({ header: true, label: r.group }); last = r.group; }
      rows.push({ label: r.card + (r.note ? " (" + r.note + ")" : ""), v: r.v, lo: r.lo, hi: r.hi, cls: "dot" });
    });
    rowsChart(host, W, rows, { dom: [-30, 80], ticks: [-20, 0, 20, 40, 60, 80], ticksNarrow: [-20, 0, 40, 80],
      fmt: (t) => (t > 0 ? "+" : "") + fmtN(t, 0), title: "Gain in tries per second, %", ref: 0, ml: 190, mlNarrow: 168, mt: 8,
      label: "Kernel gains by card" });
  };

  FIG["f-wew"] = (host, W) => {
    const d = DATA.wew, rows = [];
    rows.push({ header: true, label: "Phases 1 and 2" });
    d.rows.filter((r) => r.kind === "old").forEach((r) => rows.push({ label: r.run, v: r.v, cls: "ring" }));
    rows.push({ header: true, label: "Phase 3" });
    d.rows.filter((r) => r.kind === "new").forEach((r) => rows.push({ label: r.run, v: r.v, cls: "dot" }));
    const c = rowsChart(host, W, rows, { dom: [0.6, 1.8], ticks: [0.6, 0.8, 1.0, 1.2, 1.4, 1.6, 1.8], ticksNarrow: [0.6, 1.0, 1.4, 1.8],
      fmt: (t) => fmtN(t, 1), title: "Work needed / model mean, W / E[W]", band: [d.lo, d.hi], tick: d.p50, ml: 120, mlNarrow: 112, mt: 30,
      label: "Work over the model mean for eight D=56 runs" });
    text(c.svg, c.sx((d.lo + d.hi) / 2), c.mt - 10, "model, central 95%", { "text-anchor": "middle", class: "ttl" });
  };

  FIG["f-end"] = (host, W) => {
    const rows = [];
    rows.push({ header: true, label: "Phases 1 and 2" });
    DATA.endrate.filter((r) => r.kind === "old").forEach((r) => rows.push({ label: r.label, v: r.v, lo: r.lo, hi: r.hi, cls: "ring" }));
    rows.push({ header: true, label: "Phase 3" });
    DATA.endrate.filter((r) => r.kind === "new").forEach((r) => rows.push({ label: r.label, v: r.v, lo: r.lo, hi: r.hi, cls: "dot", bold: /pooled/.test(r.label) }));
    rowsChart(host, W, rows, { dom: [0.5, 2.5], ticks: [0.5, 1.0, 1.5, 2.0, 2.5], fmt: (t) => fmtN(t, 1),
      title: "Solution rate of the last 50 groups / bulk rate", ref: 1, ml: 180, mlNarrow: 160, mt: 8, label: "End-phase solution rate relative to bulk" });
  };

  FIG["f-forest"] = (host, W) => {
    const rows = [];
    DATA.forest.forEach((r) => {
      const pooled = r.block === "P" || r.block === "5";
      rows.push({ label: r.label.replace(/2\^(\d+)/g, "2^{$1}"), v: r.v, lo: r.lo, hi: r.hi, n: r.n, cls: "dot", bold: pooled, indent: false });
    });
    rowsChart(host, W, rows, { dom: [0.75, 1.35], ticks: [0.8, 0.9, 1.0, 1.1, 1.2, 1.3], ticksNarrow: [0.8, 1.0, 1.2],
      fmt: (t) => fmtN(t, 1), title: "Matches observed / expected", ref: 1, ml: 200, mlNarrow: 172, mt: 26, rh: 22, ncol: "n",
      label: "Observed over expected matches for each run" });
  };

  FIG["f-hw"] = (host, W) => {
    const two = W >= 640;
    const d = DATA.hw;
    const mkRows = (f) => {
      const rows = [];
      ["RTX 3090", "RTX 4090", "RTX 5080", "RTX 5090"].forEach((card) => {
        ["salad", "vast"].forEach((p) => {
          const r = d.rows.find((x) => x.card === card && x.prov === p);
          const label = card.slice(4) + " " + (p === "salad" ? "Salad" : "Vast");
          if (!r) rows.push({ label, text: "no supply", indent: false });
          else rows.push({ label, vs: r[f], lo: Math.min(...r[f]), hi: Math.max(...r[f]), cls: p === "salad" ? "dot" : "dot2", indent: false });
        });
      });
      return rows;
    };
    host.textContent = "";
    const wrap = document.createElement("div");
    wrap.style.display = "grid"; wrap.style.gridTemplateColumns = two ? "1fr 1fr" : "1fr"; wrap.style.gap = two ? "24px" : "10px";
    host.appendChild(wrap);
    const a = document.createElement("div"), b = document.createElement("div");
    wrap.appendChild(a); wrap.appendChild(b);
    const w = two ? (W - 24) / 2 : W;
    const ca = rowsChart(a, w, mkRows("rate"), { dom: [28.6, 30.6], ticks: [28.6, 29.0, 29.4, 29.8, 30.2, 30.6], ticksNarrow: [28.6, 29.4, 30.2],
      fmt: (t) => fmtN(t, 1), title: "Rate, log\u2082 tries/s", ml: 96, mt: 30, label: "Rate by card and provider" });
    key(ca.svg, 0, 14, "dot", "Salad"); key(ca.svg, 70, 14, "dot2", "Vast");
    rowsChart(b, w, mkRows("cost"), { dom: [0.04, 0.12], ticks: [0.04, 0.06, 0.08, 0.10, 0.12], ticksNarrow: [0.04, 0.08, 0.12],
      fmt: (t) => fmtN(t, 2), title: "In-task cost, $ per 2^{40} tries", ml: 96, mt: 30, label: "In-task cost by card and provider" });
  };

  // generic cartesian plot helper
  const cart = (host, W, o) => {
    const H = o.h || Math.round(Math.min(360, Math.max(250, W * 0.5)));
    const ml = o.ml || 46, mr = o.mr || 16, mt = o.mt || 34, mb = 46;
    const svg = frame(host, W, H, o.label);
    const x0 = ml, x1 = W - mr, y0 = mt, y1 = H - mb;
    const sx = (o.xlog ? logs : lin)(o.xd[0], o.xd[1], x0, x1);
    const sy = (o.ylog ? logs : lin)(o.yd[0], o.yd[1], y1, y0);
    yAxis(svg, sy, o.yt, o.yf, x0, x1, o.ytitle, y0);
    const xt = W < 520 && o.xtNarrow ? o.xtNarrow : o.xt;
    xAxis(svg, sx, xt, o.xf, y1, x0, x1, o.xtitle, false, y0);
    return { svg, sx, sy, x0, x1, y0, y1, H };
  };
  const bandPath = (sx, sy, xs, lo, hi) => {
    const up = xs.map((x, i) => [sx(x), sy(hi[i])]);
    const dn = xs.map((x, i) => [sx(x), sy(lo[i])]).reverse();
    return path(up.concat(dn)) + "Z";
  };

  FIG["f-b5m"] = (host, W) => {
    const d = DATA.b5.matches;
    const c = cart(host, W, { xd: [0, 104], yd: [0, 1600], xt: [0, 20, 40, 60, 80, 100], yt: [0, 400, 800, 1200, 1600],
      xf: (t) => fmtN(t, 0), yf: (t) => fmtN(t, 0), xtitle: "Minutes since the start of the run", ytitle: "Cumulative matches",
      mr: W < 520 ? 16 : 120, label: "Block 5 cumulative matches against time" });
    el("path", { class: "band", d: bandPath(c.sx, c.sy, d.min, d.lo, d.hi) }, c.svg);
    el("path", { class: "exp", d: path(d.min.map((m, i) => [c.sx(m), c.sy(d.exp[i])])) }, c.svg);
    el("path", { class: "obs", d: path(d.min.map((m, i) => [c.sx(m), c.sy(d.obs[i])])) }, c.svg);
    const n = d.min.length - 1;
    if (W < 520) {
      let x = lineKey(c.svg, c.x0 + 8, c.y0 + 14, "obs", "observed");
      lineKey(c.svg, c.x0 + 8, c.y0 + 32, "exp", "expected, 95% band");
      void x;
    } else {
      dot(c.svg, c.sx(d.min[n]), c.sy(d.obs[n]), "dot");
      text(c.svg, c.x1 + 9, c.sy(d.obs[n]) - 3, "observed " + fmtN(d.obs[n], 0));
      text(c.svg, c.x1 + 9, c.sy(d.exp[n]) + 15, "expected " + fmtN(d.exp[n], 0), { class: "mut" });
    }
  };

  FIG["f-b5s"] = (host, W) => {
    const d = DATA.b5.solved;
    const c = cart(host, W, { xd: [0, 104], yd: [0, 1024], xt: [0, 20, 40, 60, 80, 100], yt: [0, 256, 512, 768, 1024],
      xf: (t) => fmtN(t, 0), yf: (t) => fmtN(t, 0), xtitle: "Minutes since the start of the run", ytitle: "Solved groups (of 1,024)",
      mr: W < 520 ? 16 : 120, ml: 50, label: "Block 5 solved groups against time" });
    el("path", { class: "band", d: bandPath(c.sx, c.sy, d.min, d.lo, d.hi) }, c.svg);
    el("path", { class: "exp", d: path(d.min.map((m, i) => [c.sx(m), c.sy(d.exp[i])])) }, c.svg);
    el("path", { class: "obs", d: step(d.min.map((m, i) => [c.sx(m), c.sy(d.obs[i])])) }, c.svg);
    const n = d.min.length - 1;
    if (W < 520) {
      lineKey(c.svg, c.x0 + 8, c.y0 + 14, "obs", "observed");
      lineKey(c.svg, c.x0 + 8, c.y0 + 32, "exp", "expected, 95% band");
    } else {
      dot(c.svg, c.sx(d.min[n]), c.sy(d.obs[n]), "dot");
      text(c.svg, c.x1 + 9, c.sy(d.obs[n]) - 3, "observed " + fmtN(d.obs[n], 0));
      text(c.svg, c.x1 + 9, c.sy(d.exp[n]) + 15, "expected " + fmtN(d.exp[n], 1), { class: "mut" });
    }
  };

  FIG["f-det"] = (host, W) => {
    const d = DATA.det;
    const c = cart(host, W, { xd: [-0.5, d.length - 0.5], yd: [0.6, 1.5], xt: d.map((_, i) => i), yt: [0.6, 0.8, 1.0, 1.2, 1.4],
      xf: (i) => d[i].bin, yf: (t) => fmtN(t, 1), xtitle: "Groups still open", ytitle: "Matches observed / expected", mt: W < 520 ? 72 : 52, h: W < 520 ? 320 : 300,
      label: "Detection ratio by number of open groups" });
    el("line", { class: "ref", x1: c.x0, x2: c.x1, y1: c.sy(1), y2: c.sy(1) }, c.svg);
    const off = Math.min(14, (c.x1 - c.x0) / d.length / 5);
    d.forEach((r, i) => {
      if (r.old) { const x = c.sx(i) - off; whiskerV(c.svg, x, c.sy(Math.max(0.6, r.old[1])), c.sy(Math.min(1.5, r.old[2])), "wh2"); dot(c.svg, x, c.sy(r.old[0]), "ring2"); }
      const x = c.sx(i) + off; whiskerV(c.svg, x, c.sy(r.new[1]), c.sy(r.new[2]), "wh"); dot(c.svg, x, c.sy(r.new[0]), "dot");
    });
    const nx = key(c.svg, 0, 14, "ring2", "P1, D2, D4, D5 (verified tasks)");
    if (W < 520) key(c.svg, 0, 32, "dot", "E1 to E4 (all tries)"); else key(c.svg, nx, 14, "dot", "E1 to E4 (all tries)");
  };

  FIG["f-k"] = (host, W) => {
    const d = DATA.ksweep;
    const c = cart(host, W, { xd: [17.5, 26.5], yd: [28.6, 30.6], xt: [18, 20, 22, 24, 26], yt: [28.6, 29.0, 29.4, 29.8, 30.2, 30.6],
      xf: (t) => "2^{" + t + "}", yf: (t) => fmtN(t, 1), xtitle: "Keys in the table, K", ytitle: "Rate, log₂ tries/s", mr: 78, h: 300,
      label: "Rate against table size by card" });
    [["5090", "ln2", "ring2", "wh2"], ["3090", "ln2", "dot2", "wh2"], ["5080", "obs", "dot", "wh"]].forEach(([card, lc, dc, wc]) => {
      const s = d[card];
      el("path", { class: lc, d: path(s.map((p) => [c.sx(p.k), c.sy(p.v)])) }, c.svg);
      s.forEach((p) => { whiskerV(c.svg, c.sx(p.k), c.sy(p.lo), c.sy(p.hi), wc); dot(c.svg, c.sx(p.k), c.sy(p.v), dc); });
      const e = s[s.length - 1];
      text(c.svg, c.sx(e.k) + 12, c.sy(e.v) + 4, "RTX " + card);
    });
  };

  FIG["f-scale"] = (host, W) => {
    const d = DATA.scaling;
    const ref = d.rows[0].per;
    const c = cart(host, W, { xd: [0.8, 160], xlog: true, yd: [29.0, 29.8], xt: [1, 2, 4, 8, 16, 32, 64, 128], yt: [29.0, 29.2, 29.4, 29.6, 29.8],
      xf: (t) => fmtN(t, 0), yf: (t) => fmtN(t, 1), xtitle: "Machines alive (median over steady minutes)", ytitle: "Rate per machine, log₂ tries/s", h: 280,
      label: "Per-machine rate against fleet size" });
    el("rect", { class: "band", x: c.x0, y: c.sy(ref + d.sd), width: c.x1 - c.x0, height: c.sy(ref - d.sd) - c.sy(ref + d.sd) }, c.svg);
    el("line", { class: "exp", x1: c.x0, x2: c.x1, y1: c.sy(ref), y2: c.sy(ref) }, c.svg);
    el("path", { class: "obs", d: path(d.rows.map((r) => [c.sx(r.n), c.sy(r.per)])) }, c.svg);
    d.rows.forEach((r) => dot(c.svg, c.sx(r.n), c.sy(r.per), "dot"));
    text(c.svg, c.x1 - 4, c.sy(ref + d.sd) + 15, "one machine ± 1 sd", { "text-anchor": "end", class: "mut" });
  };

  FIG["f-tick"] = (host, W) => {
    const d = DATA.scaling;
    const c = cart(host, W, { xd: [0, 140], yd: [0, 160], xt: [0, 20, 40, 60, 80, 100, 120, 140], xtNarrow: [0, 40, 80, 120], yt: [0, 40, 80, 120, 160],
      xf: (t) => fmtN(t, 0), yf: (t) => fmtN(t, 0), xtitle: "Machines alive", ytitle: "Scheduled tick, s", h: W < 520 ? 320 : 300, mt: W < 520 ? 72 : 52,
      label: "Loop tick duration against fleet size" });
    const f = (n) => d.icpt + d.slope * n;
    el("line", { class: "ref", x1: c.x0, x2: c.x1, y1: c.sy(30), y2: c.sy(30) }, c.svg);
    text(c.svg, c.x1 - 4, c.sy(30) + 15, "tick interval, 30 s", { "text-anchor": "end", class: "mut" });
    el("line", { class: "exp", x1: c.sx(1), x2: c.sx(115), y1: c.sy(f(1)), y2: c.sy(f(115)) }, c.svg);
    el("line", { class: "proj", x1: c.sx(115), x2: c.sx(140), y1: c.sy(f(115)), y2: c.sy(f(140)) }, c.svg);
    d.rows.forEach((r) => { dot(c.svg, c.sx(r.n), c.sy(r.tick95), "ring"); });
    d.rows.forEach((r) => { dot(c.svg, c.sx(r.n), c.sy(r.tick50), "dot"); });
    const nx = key(c.svg, 0, 14, "dot", "median");
    const nx2 = key(c.svg, nx, 14, "ring", "95th percentile");
    if (W < 520) lineKey(c.svg, 0, 32, "exp", "fit to medians"); else lineKey(c.svg, nx2, 14, "exp", "fit to medians");
  };

  FIG["f-solve"] = (host, W) => {
    const names = [["P1-D56", "P1"], ["D2", "D2"], ["D4", "D4"], ["D5", "D5"]];
    const cols = W >= 600 ? 2 : 1;
    host.textContent = "";
    const top = document.createElement("div");
    host.appendChild(top);
    const ks = frame(top, W, 24, "Legend");
    let nx = lineKey(ks, 0, 16, "obs", "observed");
    nx = lineKey(ks, nx, 16, "exp", "model mean");
    bandKey(ks, nx, 16, W < 420 ? "5th–95th pct" : "model, 5th to 95th percentile");
    const wrap = document.createElement("div");
    wrap.style.display = "grid"; wrap.style.gridTemplateColumns = cols === 2 ? "1fr 1fr" : "1fr"; wrap.style.gap = cols === 2 ? "8px 24px" : "6px";
    host.appendChild(wrap);
    const w = cols === 2 ? (W - 24) / 2 : W;
    names.forEach(([key2, name], idx) => {
      const d = DATA.solve[key2];
      const cell = document.createElement("div");
      wrap.appendChild(cell);
      const lastRow = cols === 2 ? idx >= 2 : idx === 3;
      const c = cart(cell, w, { xd: [0, 1.8], yd: [0.85, 1024], ylog: true, xt: [0, 0.5, 1.0, 1.5], yt: [1, 4, 16, 64, 256, 1024],
        xf: (t) => fmtN(t, 1), yf: (t) => fmtN(t, 0), xtitle: lastRow || cols === 1 ? "Tries searched, units of 2^{47}" : "",
        ytitle: idx % cols === 0 ? "Groups still open" : "", h: 250, mt: 30, ml: 46, mr: 10, label: name + ": open groups against tries" });
      const up = d.open.map((o, i) => [c.sx(Math.min(1.8, d.p95[i])), c.sy(o)]);
      const dn = d.open.map((o, i) => [c.sx(d.p05[i]), c.sy(o)]).reverse();
      el("path", { class: "band", d: path(up.concat(dn)) + "Z" }, c.svg);
      el("path", { class: "exp", d: path(d.open.map((o, i) => [c.sx(d.mean[i]), c.sy(o)])) }, c.svg);
      el("path", { class: "obs", d: path(d.open.map((o, i) => [c.sx(Math.min(1.8, d.obs[i])), c.sy(o)])) }, c.svg);
      const n = d.open.length - 1;
      dot(c.svg, c.sx(d.obs[n]), c.sy(1), "dot");
      text(c.svg, c.x1 - 2, c.y0 + 14, name, { "text-anchor": "end", class: "hd" });
    });
  };

  const draw = () => {
    document.querySelectorAll(".chart").forEach((host) => {
      const id = host.dataset.fig;
      const W = Math.max(300, Math.floor(host.getBoundingClientRect().width));
      if (FIG[id] && host.dataset.w !== String(W)) {
        host.dataset.w = String(W);
        try { FIG[id](host, W); } catch (e) { host.textContent = "Figure could not be drawn: " + e.message; }
      }
    });
  };
  draw();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { document.querySelectorAll(".chart").forEach((h) => { h.dataset.w = ""; }); draw(); });
  let timer = null;
  window.addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(draw, 120); });
}
