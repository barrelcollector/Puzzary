"""Loopback-only admin page for resetting a disposable demo deployment."""
from __future__ import annotations

import base64
import hmac
import html
import secrets
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

BIND = "127.0.0.1"
PORT = 8780
UNIT = "puzzary-server-demo-reset.service"
CSRF = secrets.token_urlsafe(32)
PASSWORD = Path("operator-password").read_text().strip() if __name__ == "__main__" else ""
EXPECTED_AUTH = "Basic " + base64.b64encode(f"operator:{PASSWORD}".encode()).decode()


class OperatorPage(BaseHTTPRequestHandler):
    def reply(self, status, body="", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body.encode())

    def authorized(self):
        if self.headers.get("Host") != f"{BIND}:{PORT}":
            self.reply(403)
            return False
        actual = self.headers.get("Authorization", "")
        if not hmac.compare_digest(actual.encode(), EXPECTED_AUTH.encode()):
            self.reply(401, "Operator sign-in required.", [("WWW-Authenticate", 'Basic realm="Puzzary demo operator"')])
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path != "/":
            self.reply(404)
            return
        result = subprocess.run(
            ["systemctl", "show", UNIT, "--property=ActiveState,Result"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        status = html.escape(result.stdout.strip()) or "Status unavailable"
        self.reply(200, f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Puzzary Demo Server operator</title><h1>Puzzary Demo Server</h1>
<pre>{status}</pre>
<form method="post" action="/reset">
<input type="hidden" name="csrf" value="{CSRF}">
<label><input type="checkbox" name="confirm" value="yes" required>
Restore the seeded database and files and end active visitor sessions</label>
<button type="submit">Reset Demo Server</button>
</form></html>""")

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/reset":
            self.reply(404)
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or not 0 < int(length) <= 2048:
            self.reply(400)
            return
        fields = parse_qs(self.rfile.read(int(length)).decode("ascii", errors="replace"))
        token = fields.get("csrf", [""])[0]
        if not hmac.compare_digest(token.encode(), CSRF.encode()) or fields.get("confirm") != ["yes"]:
            self.reply(403, "Reset confirmation is required.")
            return
        result = subprocess.run(
            ["systemctl", "start", "--no-block", UNIT], timeout=5, check=False,
        )
        if result.returncode:
            self.reply(503, "Could not start the demo reset.")
            return
        self.reply(202, '<p>Reset requested.</p><a href="/">Check reset status</a>')


if __name__ == "__main__":
    if len(PASSWORD) < 24:
        raise SystemExit("A separate operator password of at least 24 characters is required.")
    ThreadingHTTPServer((BIND, PORT), OperatorPage).serve_forever()
