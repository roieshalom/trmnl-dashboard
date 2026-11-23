#!/usr/bin/env python3
"""
Local design app for the TRMNL dashboard.

Run it:
    python3 editor_server.py

Then it opens http://127.0.0.1:8723/ in your browser. Design your layout,
click Preview to see the real rendered dashboard, and click Publish to deploy
it (it commits layout.json and pushes; the GitHub Action does the rest).

Uses only the Python standard library + your existing generate.py — nothing to
install. Serves on localhost only; nothing is exposed to the internet.
"""

import json
import os
import random
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE        = os.path.dirname(os.path.abspath(__file__))
LAYOUT_PATH = os.path.join(HERE, "layout.json")
EDITOR_HTML = os.path.join(HERE, "editor.html")
LATEST_PNG  = os.path.join(HERE, "public", "images", "latest.png")
PORT        = 8723


def _git(*args):
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def _render(extra_env=None):
    """Run generate.py; return (ok, message)."""
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    r = subprocess.run([sys.executable, "generate.py"], cwd=HERE,
                       capture_output=True, text=True, env=env)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html", "/editor.html"):
            with open(EDITOR_HTML, "rb") as fh:
                return self._send(200, fh.read(), "text/html; charset=utf-8")
        if path == "/layout.json":
            data = open(LAYOUT_PATH, "rb").read() if os.path.exists(LAYOUT_PATH) else b"{}"
            return self._send(200, data)
        if path == "/preview.png":
            if os.path.exists(LATEST_PNG):
                with open(LATEST_PNG, "rb") as fh:
                    return self._send(200, fh.read(), "image/png")
            return self._send(404, b"no preview yet", "text/plain")
        return self._send(404, '{"error":"not found"}')

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/save":
                layout = self._read_json()
                with open(LAYOUT_PATH, "w") as fh:
                    json.dump(layout, fh, indent=2)
                return self._send(200, '{"ok":true}')

            if path == "/preview":
                layout = self._read_json()
                with open(LAYOUT_PATH, "w") as fh:
                    json.dump(layout, fh, indent=2)
                qs = parse_qs(urlparse(self.path).query)
                extra = {}
                if qs.get("shuffle"):           # the "Another quote" button
                    extra["QUOTE_PICK"] = str(random.randrange(1, 100_000))
                ok, msg = _render(extra)
                if not ok:
                    return self._send(500, json.dumps({"error": msg[-1200:]}))
                return self._send(200, json.dumps({"ok": True}))

            if path == "/publish":
                layout = self._read_json()
                with open(LAYOUT_PATH, "w") as fh:
                    json.dump(layout, fh, indent=2)
                log = []
                code, out = _git("add", "layout.json")
                log.append("add: " + out)
                code, out = _git("commit", "-m", "Update dashboard layout via editor")
                log.append("commit: " + out)
                if "nothing to commit" in out:
                    return self._send(200, json.dumps(
                        {"ok": True, "unchanged": True, "log": log}))
                _git("pull", "--rebase", "origin", "main")
                code, out = _git("push", "origin", "main")
                log.append("push: " + out)
                if code != 0:
                    return self._send(500, json.dumps({"error": "\n".join(log)}))
                return self._send(200, json.dumps({"ok": True, "log": log}))

            return self._send(404, '{"error":"not found"}')
        except Exception as exc:  # noqa: BLE001
            return self._send(500, json.dumps({"error": str(exc)}))

    def log_message(self, *a):   # keep the terminal quiet
        pass


def main():
    url = f"http://127.0.0.1:{PORT}/"
    print("\n  TRMNL dashboard editor")
    print("  Open this in your browser:  " + url)
    print("  Press Ctrl+C here to stop.\n")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")


if __name__ == "__main__":
    main()
