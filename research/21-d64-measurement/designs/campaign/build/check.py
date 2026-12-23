#!/usr/bin/env python3
"""Render every report headless and check it.

    python3 build/check.py                      # every reports/*.html, all widths and themes
    python3 build/check.py reports/d00-plain.html --shots pages
    python3 build/check.py --widths 400 --themes dark --shots figures

For each report, at 1280, 720 and 400 px wide, light and dark (data-theme on <html>):
fails on console errors / uncaught exceptions, sideways page scroll, a figure without drawn
marks (or showing its error box), KaTeX errors, unresolved directives or cross-references,
leftover build tokens, and visible text under 12 px. Writes screenshots (full page in
segments, plus one crop per figure) and results.json to
/tmp/claude-1000/s/351547249423/scratchpad/campaign-checks/<report>/ and prints one line per report.

Chrome is driven over the DevTools protocol (google-chrome --headless=new): the window cannot
be narrower than 500 px, so widths are set with Emulation.setDeviceMetricsOverride.
Only the system python3 is needed (stdlib websocket client below).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
SHOTS = Path("/tmp/claude-1000/s/351547249423/scratchpad/campaign-checks")
WIDTHS = [1280, 720, 400]
THEMES = ["light", "dark"]


# ----------------------------------------------------------------------------- websocket + CDP
class WS:
    def __init__(self, url: str, timeout: float = 60):
        u = urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake failed")
            buf += chunk
        head, self.rest = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError(head.decode(errors="replace"))

    def _read(self, n: int) -> bytes:
        out = self.rest[:n]
        self.rest = self.rest[n:]
        while len(out) < n:
            chunk = self.sock.recv(max(65536, n - len(out)))
            if not chunk:
                raise ConnectionError("websocket closed")
            out += chunk
        if len(out) > n:
            self.rest = out[n:] + self.rest
            out = out[:n]
        return out

    def send(self, text: str):
        data = text.encode()
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(hdr) + masked)

    def recv(self) -> str:
        parts = []
        while True:
            b0, b1 = self._read(2)
            fin, op = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else None
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if op == 0x8:
                raise ConnectionError("websocket closed by peer")
            if op == 0x9:  # ping -> pong
                continue
            if op in (0x1, 0x2, 0x0):
                parts.append(payload)
                if fin:
                    return b"".join(parts).decode()


class CDP:
    def __init__(self, ws_url: str):
        self.ws = WS(ws_url)
        self.next_id = 0
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None, session: str | None = None,
             timeout: float = 60):
        self.next_id += 1
        mid = self.next_id
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        end = time.time() + timeout
        while True:
            self.ws.sock.settimeout(max(0.1, end - time.time()))
            try:
                m = json.loads(self.ws.recv())
            except socket.timeout:
                raise TimeoutError(f"{method} timed out") from None
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error'].get('message')}")
                return m.get("result", {})
            if "method" in m:
                self.events.append(m)

    def wait_event(self, method: str, session: str | None, timeout: float):
        end = time.time() + timeout
        while time.time() < end:
            for i, e in enumerate(self.events):
                if e.get("method") == method and (session is None or e.get("sessionId") == session):
                    return self.events.pop(i)
            self.ws.sock.settimeout(max(0.05, end - time.time()))
            try:
                self.events.append(json.loads(self.ws.recv()))
            except socket.timeout:
                break
        return None

    def pump(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end:
            self.ws.sock.settimeout(max(0.05, end - time.time()))
            try:
                self.events.append(json.loads(self.ws.recv()))
            except socket.timeout:
                break


def start_chrome(tmp: Path):
    exe = shutil.which("google-chrome") or shutil.which("chromium") or "google-chrome"
    proc = subprocess.Popen(
        [exe, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={tmp}",
         "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--hide-scrollbars",
         "--mute-audio", "--disable-extensions", "--allow-file-access-from-files", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    end = time.time() + 30
    while time.time() < end:
        line = proc.stderr.readline()
        m = re.search(r"DevTools listening on (ws://\S+)", line or "")
        if m:
            return proc, m.group(1)
        if proc.poll() is not None:
            break
    proc.kill()
    raise RuntimeError("could not start headless Chrome")


# ----------------------------------------------------------------------------- page checks
THEME_JS = """(function(){var t=%s;function s(){var d=document.documentElement;if(d){d.setAttribute('data-theme',t);return true}return false}
if(!s()){new MutationObserver(function(m,o){if(s())o.disconnect()}).observe(document,{childList:true,subtree:true})}})();"""

CHECK_JS = r"""
(() => {
  const W = window.innerWidth, out = {width: W};
  const de = document.documentElement;
  out.scrollWidth = Math.max(de.scrollWidth, document.body ? document.body.scrollWidth : 0);
  out.sideways = out.scrollWidth > W + 1;
  out.offenders = [];
  if (out.sideways) {
    const scrollers = el => { for (let p = el.parentElement; p; p = p.parentElement) {
      const ox = getComputedStyle(p).overflowX; if (ox === 'auto' || ox === 'scroll' || ox === 'hidden' || ox === 'clip') return true; } return false; };
    for (const el of document.body.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.right > W + 1 && r.width > 0 && !scrollers(el)) {
        out.offenders.push((el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).join('.') : '')).slice(0, 90) + ' right=' + Math.round(r.right));
        if (out.offenders.length >= 6) break;
      }
    }
  }
  out.figures = [];
  for (const f of document.querySelectorAll('figure.c-figure')) {
    const id = f.getAttribute('data-figure');
    const err = f.querySelector('.c-chart-error');
    const svg = f.querySelector('.c-chart svg');
    let marks = 0;
    if (svg) for (const m of svg.querySelectorAll('.c-mark')) {
      try { const b = m.getBBox(); if (b.width > 0 || b.height > 0) marks++; } catch (e) {}
    }
    // chart labels (reference, zone, callout, direct labels): none may overlap another or leave
    // the chart's width (STANDARD 10: readable at 400 px, nothing clipped)
    const clash = [], clipped = [];
    if (svg) {
      const sr = svg.getBoundingClientRect();
      const box = t => { const b = t.getBoundingClientRect(); return {x: b.left, y: b.top, w: b.width, h: b.height, t: t.textContent.trim().slice(0, 40), g: t.closest('.c-callout-g')}; };
      const labs = Array.from(svg.querySelectorAll('.c-labels text, .c-direct-labels text')).map(box).filter(b => b.w > 0);
      for (let i = 0; i < labs.length; i++) for (let j = i + 1; j < labs.length; j++) {
        const a = labs[i], b = labs[j];
        if (a.g && a.g === b.g) continue;
        const ox = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x), oy = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
        if (ox > 2 && oy > 3) clash.push(a.t + ' / ' + b.t);
      }
      for (const t of svg.querySelectorAll('text')) {
        if (t.getAttribute('aria-hidden') === 'true') continue;
        const b = t.getBoundingClientRect();
        if (b.width > 0 && (b.left < sr.left - 1.5 || b.right > sr.right + 1.5)) clipped.push(t.textContent.trim().slice(0, 40));
      }
    }
    const r = f.getBoundingClientRect();
    out.figures.push({id, error: err ? err.textContent : null, marks, missing: f.classList.contains('c-missing'), clash, clipped,
      top: r.top + window.scrollY, left: r.left, width: r.width, height: r.height,
      state: (f.querySelector('.c-chart') || {}).getAttribute ? f.querySelector('.c-chart').getAttribute('data-state') : null});
  }
  out.tables = [];
  for (const t of document.querySelectorAll('figure.c-tablefig')) {
    const r = t.getBoundingClientRect();
    out.tables.push({id: t.getAttribute('data-table'), top: r.top + window.scrollY, left: r.left, width: r.width, height: r.height});
  }
  out.katexLoaded = !!window.katex;
  out.math = document.querySelectorAll('.c-math').length;
  out.mathDone = document.querySelectorAll('.c-math.c-math-done').length;
  out.katexErrors = Array.from(document.querySelectorAll('.katex-error')).map(e => (e.getAttribute('title') || e.textContent).slice(0, 160));
  out.unresolved = Array.from(document.querySelectorAll('.c-unresolved')).map(e => e.textContent.slice(0, 80));
  const text = document.body.innerText;
  out.leftovers = [];
  for (const re of [/\[\[[^\]]{0,60}\]\]/g, /<!--[\s\S]{0,60}/g, /\{#[\w-]+[^}]{0,30}\}/g, /[]/g]) {
    const m = text.match(re); if (m) out.leftovers.push(...m.slice(0, 5));
  }
  // visible text under 12 px (KaTeX internals excluded)
  const small = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n, checked = 0;
  while ((n = walker.nextNode()) && small.length < 8) {
    if (!n.nodeValue.trim()) continue;
    const el = n.parentElement; if (!el || el.closest('.katex, script, style, [hidden], .c-tip')) continue;
    if (checked++ > 60000) break;
    const cs = getComputedStyle(el);
    if (parseFloat(cs.fontSize) < 11.95 && cs.visibility !== 'hidden' && el.getClientRects().length) {
      const det = el.closest('details'); if (det && !det.open && !el.closest('summary')) continue;
      small.push(el.tagName.toLowerCase() + '.' + (typeof el.className === 'string' ? el.className : (el.className.baseVal || '')) + ' ' + cs.fontSize + ' "' + n.nodeValue.trim().slice(0, 30) + '"');
    }
  }
  out.smallText = small;
  const ps = Array.from(document.querySelectorAll('main p, article p, .page p, body > p')).slice(0, 400).map(p => parseFloat(getComputedStyle(p).fontSize));
  ps.sort((a, b) => a - b);
  out.bodyFontPx = ps.length ? ps[Math.floor(ps.length / 2)] : null;
  out.height = Math.max(de.scrollHeight, document.body.scrollHeight);
  out.dataTheme = de.getAttribute('data-theme');
  return JSON.stringify(out);
})()
"""


SEG_VIEWPORT = 1600   # viewport height for page segments (Chrome paints a normal viewport)
MAX_VIEWPORT = 8000   # an element taller than this is cut at this height


def set_viewport(cdp: CDP, sess: str, width: int, height: int):
    cdp.call("Emulation.setDeviceMetricsOverride",
             {"width": width, "height": int(height), "deviceScaleFactor": 1, "mobile": False}, sess)


def viewport_png(cdp: CDP, sess: str) -> bytes:
    return base64.b64decode(cdp.call("Page.captureScreenshot", {"format": "png"}, sess)["data"])


SCROLL_JS = """(function(id, pad){var e=document.getElementById(id); if(!e) return null;
var r=e.getBoundingClientRect(); window.scrollTo(0, Math.max(0, r.top + scrollY - pad));
r=e.getBoundingClientRect(); return JSON.stringify({top:r.top, left:r.left, w:r.width, h:r.height});})(%s, %d)"""


def shoot_element(cdp: CDP, sess: str, width: int, el_id: str, path: Path, state: dict) -> bool:
    """Scroll the element to the top of a normal viewport (taller only if the element needs it),
    capture the viewport and crop to the element (whole viewport if PIL is missing)."""
    pad = 8

    def place():
        r = cdp.call("Runtime.evaluate", {"expression": SCROLL_JS % (json.dumps(el_id), pad),
                                          "returnByValue": True}, sess)
        v = r.get("result", {}).get("value")
        return json.loads(v) if v else None

    box = place()
    if not box or box["h"] <= 0:
        return False
    need = int(min(box["h"] + 2 * pad + 4, MAX_VIEWPORT))
    if need > state["vh"]:
        state["vh"] = need
        set_viewport(cdp, sess, width, need)
        cdp.pump(0.3)
        box = place()
        if not box:
            return False
    cdp.pump(0.12)  # let the scrolled viewport paint
    data = viewport_png(cdp, sess)
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        x0, y0 = max(0, int(box["left"]) - pad), max(0, int(box["top"]) - pad)
        x1 = min(im.width, int(box["left"] + box["w"]) + pad)
        y1 = min(im.height, int(box["top"] + box["h"]) + pad)
        im.crop((x0, y0, x1, y1)).save(path)
    except Exception:  # noqa: BLE001  (no PIL: keep the whole viewport)
        path.write_bytes(data)
    return True


def check_config(cdp: CDP, url: str, width: int, theme: str, outdir: Path, shots: str,
                 timeout: float, max_segments: int = 6, table_widths=(400,)):
    tgt = cdp.call("Target.createTarget", {"url": "about:blank"})["targetId"]
    sess = cdp.call("Target.attachToTarget", {"targetId": tgt, "flatten": True})["sessionId"]
    res = {"width": width, "theme": theme, "console": [], "network": [], "fail": []}
    try:
        for m in ("Page.enable", "Runtime.enable", "Log.enable"):
            cdp.call(m, {}, sess)
        cdp.call("Emulation.setDeviceMetricsOverride",
                 {"width": width, "height": 900, "deviceScaleFactor": 1, "mobile": False}, sess)
        cdp.call("Emulation.setEmulatedMedia",
                 {"features": [{"name": "prefers-color-scheme", "value": theme}]}, sess)
        cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": THEME_JS % json.dumps(theme)},
                 sess)
        cdp.events.clear()
        cdp.call("Page.navigate", {"url": url}, sess)
        if not cdp.wait_event("Page.loadEventFired", sess, timeout):
            res["fail"].append("page did not finish loading")
        cdp.call("Runtime.evaluate", {
            "expression": "Promise.all([document.fonts ? document.fonts.ready : 0, "
                          "window.LabCharts ? window.LabCharts.ready : 0]).then(() => 1)",
            "awaitPromise": True, "returnByValue": True}, sess, timeout=timeout)
        cdp.pump(0.6)  # ResizeObserver re-renders, late console messages
        r = cdp.call("Runtime.evaluate", {"expression": CHECK_JS, "returnByValue": True}, sess,
                     timeout=timeout)
        page = json.loads(r["result"]["value"])
        res["page"] = page
        for e in [e for e in cdp.events if e.get("sessionId") == sess]:
            m, p = e.get("method"), e.get("params", {})
            if m == "Runtime.exceptionThrown":
                d = p.get("exceptionDetails", {})
                res["console"].append("exception: " + (d.get("exception", {}).get("description")
                                                       or d.get("text", ""))[:300])
            elif m == "Runtime.consoleAPICalled" and p.get("type") in ("error", "assert"):
                res["console"].append("console.error: " + " ".join(
                    str(a.get("value", a.get("description", ""))) for a in p.get("args", []))[:300])
            elif m == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
                ent = p["entry"]
                if ent.get("source") == "network":
                    res["network"].append(f"{ent.get('text', '')[:160]} {ent.get('url', '')[:120]}")
                else:
                    res["console"].append(f"log: {ent.get('text', '')[:300]}")
        cdp.events = [e for e in cdp.events if e.get("sessionId") != sess]
        # verdicts
        if res["console"]:
            res["fail"].append(f"{len(res['console'])} console error(s)")
        if page["sideways"]:
            res["fail"].append(f"sideways scroll: scrollWidth {page['scrollWidth']} > {width}")
        bad = [f for f in page["figures"] if f["error"] or f["missing"] or f["marks"] == 0]
        if bad:
            res["fail"].append(f"{len(bad)} figure(s) not drawn: " + ", ".join(
                f"{f['id']}" + (f" ({f['error'][:120]})" if f["error"] else "") for f in bad[:6]))
        lab = [f for f in page["figures"] if f.get("clash") or f.get("clipped")]
        if lab:
            res["fail"].append(f"{len(lab)} figure(s) with colliding or clipped chart labels: " + ", ".join(
                f"{f['id']} ({'; '.join((f.get('clash') or [])[:1] + [('clipped: ' + c) for c in (f.get('clipped') or [])[:1]])})"
                for f in lab[:4]))
        if page["katexErrors"]:
            res["fail"].append(f"{len(page['katexErrors'])} KaTeX error(s)")
        if page["katexLoaded"] and page["mathDone"] < page["math"]:
            res["fail"].append(f"{page['math'] - page['mathDone']} math element(s) not rendered")
        if page["unresolved"]:
            res["fail"].append(f"{len(page['unresolved'])} unresolved reference(s)")
        if page["leftovers"]:
            res["fail"].append("leftover directives/tokens: " + "; ".join(page["leftovers"][:4]))
        if page["smallText"]:
            res["fail"].append(f"text under 12 px: {page['smallText'][:2]}")
        if page["dataTheme"] != theme:
            res["fail"].append(f"data-theme is {page['dataTheme']!r}, expected {theme!r}")
        # screenshots
        tag = f"{width}-{theme}"
        if shots in ("all", "pages"):
            # scroll a normal viewport down the page; one PNG per viewport
            set_viewport(cdp, sess, width, SEG_VIEWPORT)
            cdp.pump(0.3)
            H = int(page["height"])
            for i, y in enumerate(range(0, H, SEG_VIEWPORT)):
                if max_segments and i >= max_segments:
                    break
                cdp.call("Runtime.evaluate", {"expression": f"window.scrollTo(0, {y})"}, sess)
                cdp.pump(0.15)
                (outdir / f"page-{tag}-{i:02d}.png").write_bytes(viewport_png(cdp, sess))
        if shots in ("all", "figures"):
            state = {"vh": 900}
            set_viewport(cdp, sess, width, state["vh"])
            cdp.pump(0.3)
            for f in page["figures"]:
                if f["id"]:
                    shoot_element(cdp, sess, width, f"fig-{f['id']}",
                                  outdir / f"fig-{safe_name(f['id'])}-{tag}.png", state)
            if width in table_widths:
                for t in page.get("tables", []):
                    if t["id"]:
                        shoot_element(cdp, sess, width, f"tab-{t['id']}",
                                      outdir / f"tab-{safe_name(t['id'])}-{tag}.png", state)
    except Exception as e:  # noqa: BLE001
        res["fail"].append(f"check aborted: {e}")
    finally:
        try:
            cdp.call("Target.closeTarget", {"targetId": tgt})
        except Exception:  # noqa: BLE001
            pass
    return res


def safe_name(s) -> str:
    return re.sub(r"[^\w-]", "_", s or "x")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Headless checks for reports/*.html")
    ap.add_argument("reports", nargs="*", type=Path, help="report files (default: reports/*.html)")
    ap.add_argument("--widths", default=",".join(map(str, WIDTHS)))
    ap.add_argument("--themes", default=",".join(THEMES))
    ap.add_argument("--shots", default="all", choices=["all", "pages", "figures", "none"])
    ap.add_argument("--out", type=Path, default=SHOTS)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--max-segments", type=int, default=6,
                    help="page screenshots per config, one per 1,600 px viewport (0 = the whole page)")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args(argv)
    reports = args.reports or sorted((ROOT / "reports").glob("*.html"))
    if not reports:
        print("no reports to check")
        return 1
    widths = [int(w) for w in args.widths.split(",") if w]
    themes = [t for t in args.themes.split(",") if t]
    tmp = Path(tempfile.mkdtemp(prefix="chrome-", dir="/tmp/claude-1000/s/351547249423/scratchpad"))
    proc, ws_url = start_chrome(tmp)
    summary, all_ok = [], True
    try:
        cdp = CDP(ws_url)
        for rep in reports:
            rep = rep.resolve()
            name = rep.stem
            outdir = args.out / name
            if outdir.exists():
                shutil.rmtree(outdir)
            outdir.mkdir(parents=True)
            results = []
            for w in widths:
                for t in themes:
                    r = check_config(cdp, rep.as_uri(), w, t, outdir, args.shots, args.timeout,
                                     args.max_segments)
                    results.append(r)
                    if args.verbose:
                        print(f"  {name} {w}px {t}: " + ("ok" if not r["fail"] else
                                                          "; ".join(r["fail"])))
                        for c in r["console"][:5]:
                            print(f"      {c}")
            (outdir / "results.json").write_text(json.dumps(results, indent=1))
            fails = [(r["width"], r["theme"], f) for r in results for f in r["fail"]]
            figs = max((len(r.get("page", {}).get("figures", [])) for r in results), default=0)
            net = sorted({n for r in results for n in r["network"]})
            katex = all(r.get("page", {}).get("katexLoaded") for r in results)
            if fails:
                all_ok = False
                first = "; ".join(f"{w}px {t}: {f}" for w, t, f in fails[:3])
                more = f" (+{len(fails) - 3} more)" if len(fails) > 3 else ""
                line = f"{name}: FAIL  {first}{more}"
            else:
                line = (f"{name}: PASS  {len(results)} configs ({','.join(map(str, widths))} px x "
                        f"{'/'.join(themes)}), {figs} figures drawn, 0 console errors, "
                        f"KaTeX {'rendered' if katex else 'NOT loaded (fallback text)'}")
            if net:
                line += f"  [network: {len(net)} failed request(s)]"
            line += f"  -> {outdir}"
            summary.append(line)
            print(line, flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:  # noqa: BLE001
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{sum(1 for s in summary if ': PASS' in s)}/{len(summary)} report(s) passed")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
