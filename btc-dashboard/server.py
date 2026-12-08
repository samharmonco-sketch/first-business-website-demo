#!/usr/bin/env python3
"""Tiny local server for the BTC dashboard.

Run:  python3 server.py      (Windows: py server.py)
Then the dashboard opens at http://localhost:8000

Why: Kalshi does not let web pages read its market data directly (browsers block
it with CORS). This server serves the dashboard and fetches Kalshi's public
BTC 15-minute market for it. It only listens on your own computer (127.0.0.1)
and only forwards that one read-only Kalshi request. Press Ctrl+C to stop.

If the background recorder (recorder.py) has created recorder.db, the dashboard also reads
its history from /api/db/windows and /api/db/status (read-only).
"""
import http.server
import json
import os
import time
import urllib.parse
import urllib.request
import webbrowser

PORT = 8000
HERE = os.path.dirname(os.path.abspath(__file__))
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets"
ALLOWED_PARAMS = {"series_ticker", "status", "limit"}


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=HERE, **kwargs)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/api/kalshi/markets":
            return self.kalshi(url.query)
        if url.path in ("/api/db/windows", "/api/db/status"):
            return self.db(url.path.rsplit("/", 1)[1])
        if url.path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def kalshi(self, query):
        params = {k: v for k, v in urllib.parse.parse_qsl(query) if k in ALLOWED_PARAMS}
        req = urllib.request.Request(
            KALSHI + "?" + urllib.parse.urlencode(params),
            headers={"Accept": "application/json", "User-Agent": "btc-dashboard-local"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                body, status = r.read(), r.status
        except Exception as e:  # network error or Kalshi error: page falls back to its model odds
            body, status = ('{"error": "%s"}' % type(e).__name__).encode(), 502
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def db(self, kind):
        """Read-only views of the recorder database. 404 when the recorder has never run."""
        import store  # shared with recorder.py
        if not os.path.exists(store.DB_PATH):
            return self.send_json({"error": "no recorder database yet - start recorder.py"}, 404)
        try:
            conn = store.connect(readonly=True)
            try:
                data = store.windows_payload(conn) if kind == "windows" else store.status_payload(conn, int(time.time()))
            finally:
                conn.close()
            self.send_json(data)
        except Exception as e:
            self.send_json({"error": type(e).__name__}, 500)

    def send_json(self, data, status=200):
        body = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep the terminal quiet
        pass


if __name__ == "__main__":
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"BTC dashboard running at http://localhost:{PORT}  (Ctrl+C to stop)")
    webbrowser.open(f"http://localhost:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
