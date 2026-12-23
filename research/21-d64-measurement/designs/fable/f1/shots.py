"""Headless-Chrome checks of report.html over the DevTools protocol.

usage: python3 shots.py <width> <theme: light|dark|auto-dark|none> <anchor[,anchor...]> [height]
Writes PNGs to the scratchpad and prints layout checks (sideways scroll, smallest font, console errors).
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websocket

OUT = Path("/tmp/claude-1000/s/351547249423/scratchpad/f1")
URL = "file://" + str(Path(__file__).parent / "report.html")


class CDP:
    def __init__(self, ws):
        self.ws, self.n, self.events = ws, 0, []

    def call(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.n:
                return m.get("result", m)
            self.events.append(m)

    def ev(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        return r.get("result", {}).get("value")


def main():
    width = int(sys.argv[1])
    theme = sys.argv[2]
    anchors = sys.argv[3].split(",")
    height = int(sys.argv[4]) if len(sys.argv) > 4 else 900
    port = 9333 + width % 100
    prof = OUT / f"prof-{width}"
    proc = subprocess.Popen(["google-chrome", "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--remote-debugging-port={port}",
                             f"--user-data-dir={prof}", "--no-first-run", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                break
            except Exception:
                time.sleep(0.2)
        page = [t for t in tabs if t["type"] == "page"][0]
        c = CDP(websocket.create_connection(page["webSocketDebuggerUrl"], timeout=60, suppress_origin=True))
        c.call("Page.enable"); c.call("Runtime.enable"); c.call("Log.enable")
        c.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=width < 600)
        if theme == "auto-dark":
            c.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark"}])
        c.call("Page.navigate", url=URL)
        time.sleep(2.5)
        if theme in ("light", "dark"):
            c.ev(f"document.documentElement.setAttribute('data-theme','{theme}')")
        c.ev("document.fonts.ready.then(()=>1)")
        time.sleep(0.6)
        info = c.ev("""(() => {
          const de = document.documentElement;
          let minf = 99, where = '';
          const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          while (w.nextNode()) { const n = w.currentNode; if (!n.textContent.trim()) continue; const p = n.parentElement;
            if (p.closest('script,style')) continue;
            const f = parseFloat(getComputedStyle(p).fontSize); if (f < minf) { minf = f; where = p.tagName + ':' + n.textContent.trim().slice(0, 30); } }
          const wide = [...document.querySelectorAll('main *')].filter(e => { const r = e.getBoundingClientRect(); return r.right > innerWidth + 1 && !e.closest('.tw') && !e.closest('.eq .body'); }).slice(0, 5).map(e => e.tagName + '.' + e.className + '#' + (e.id || (e.closest('[id]') || {}).id));
          return {scrollW: de.scrollWidth, innerW: innerWidth, height: de.scrollHeight, minFont: minf, minWhere: where, overflowing: wide,
                  fonts: [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family + ' ' + f.weight + ' ' + f.style),
                  charts: [...document.querySelectorAll('.chart')].map(h => h.dataset.fig + ':' + (h.querySelector('svg') ? 'ok' : h.textContent.slice(0, 60)))};
        })()""")
        print(json.dumps(info))
        errs = [e for e in c.events if e.get("method") in ("Runtime.exceptionThrown", "Log.entryAdded")]
        for e in errs[:8]:
            print("EVENT", json.dumps(e)[:400])
        for a in anchors:
            if a.startswith("y"):
                c.ev(f"window.scrollTo(0, {int(a[1:])})")
            else:
                c.ev(f"(() => {{ const e = document.getElementById('{a}'); window.scrollTo(0, e.getBoundingClientRect().top + scrollY - 12); }})()")
            time.sleep(0.35)
            r = c.call("Page.captureScreenshot", format="png")
            fn = OUT / f"{a}-{width}-{theme}.png"
            fn.write_bytes(base64.b64decode(r["data"]))
            print(fn)
    finally:
        proc.terminate()


if __name__ == "__main__":
    main()
