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

"My calls" (/api/calls): your Up/Down calls are saved in recorder.db. When you click, this server
fetches Kalshi's YES bid/ask itself at that moment (not the page's older copy), so the paper
profit uses the real price you could have bought at. One call per window; it can't be changed.
"""
import http.server
import json
import os
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime

PORT = 8000
HERE = os.path.dirname(os.path.abspath(__file__))
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets"
ALLOWED_PARAMS = {"series_ticker", "status", "limit"}


def kalshi_get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "btc-dashboard-local"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read())


def iso_ts(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def num(v):
    return float(v) if v not in (None, "") else None


def cents(m, key):
    """Kalshi prices: '<key>_dollars' strings (newer API) or '<key>' integer cents (older)."""
    if m.get(key + "_dollars") is not None:
        return round(float(m[key + "_dollars"]) * 100, 2)
    return float(m[key]) if m.get(key) is not None else None


def current_market():
    """The KXBTC15M market that's open right now (the soonest to close), fetched fresh. None if Kalshi fails."""
    for _ in range(2):
        try:
            j = kalshi_get(KALSHI + "?" + urllib.parse.urlencode({"series_ticker": "KXBTC15M", "status": "open", "limit": 10}))
            now = time.time()
            ms = [m for m in j.get("markets", []) if iso_ts(m["close_time"]) > now]
            return min(ms, key=lambda m: iso_ts(m["close_time"])) if ms else None
        except Exception:
            time.sleep(0.5)
    return None


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=HERE, **kwargs)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/api/kalshi/markets":
            return self.kalshi(url.query)
        if url.path in ("/api/db/windows", "/api/db/status"):
            return self.db(url.path.rsplit("/", 1)[1])
        if url.path == "/api/calls":
            return self.calls_get()
        if url.path == "/api/calls.csv":
            return self.calls_csv()
        if url.path in ("/api/research/calibration", "/api/research/runs", "/api/research/paper",
                        "/api/research/pipeline", "/api/research/findings"):
            market = (urllib.parse.parse_qs(url.query).get("market") or [""])[0]
            return self.research(url.path.rsplit("/", 1)[1], market if market.isalnum() else "")
        if url.path == "/":
            self.path = "/index.html"
        self._nocache = url.path in ("/", "/index.html")   # always fetch the newest page after an update
        return super().do_GET()

    def end_headers(self):
        if getattr(self, "_nocache", False):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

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

    # ---------- Research lab (read-only; backtests are run with research/lab.py) ----------
    research_cache = {}

    def research(self, kind, market=""):
        import store
        from research import engine
        if not os.path.exists(store.DB_PATH):
            return self.send_json({"error": "no recorder database yet"}, 404)
        try:
            ck = kind + ":" + market
            hit = Handler.research_cache.get(ck)
            if kind == "calibration" and hit and time.time() - hit[0] < 600:   # heavy-ish: cache 10 minutes
                return self.send_json(hit[1])
            conn = store.connect(readonly=True)
            try:
                if kind == "paper":
                    from research import paper
                    data = paper.payload(conn)
                elif kind == "pipeline":
                    from research import pipeline
                    data = pipeline.payload(conn)
                elif kind == "findings":
                    from research import knowledge
                    data = dict(findings=knowledge.latest(conn, 8), file="research/FINDINGS.md")
                else:
                    data = engine.calibration_payload(conn, market or None) if kind == "calibration" else engine.latest_runs(conn)
            finally:
                conn.close()
            Handler.research_cache[ck] = (time.time(), data)
            self.send_json(data)
        except Exception as e:
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)

    # ---------- My calls ----------
    def local_request(self):
        """Only this computer's dashboard may save calls (blocks other websites from posting to localhost)."""
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("localhost", "127.0.0.1") and self.headers.get("Content-Type", "").startswith("application/json")

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/api/calls":
            return self.send_json({"error": "not found"}, 404)
        if not self.local_request():
            return self.send_json({"error": "forbidden"}, 403)
        import store
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10000)) or b"{}")
            call = body.get("call")
            if call not in ("up", "down"):
                return self.send_json({"error": "call must be up or down"}, 400)
            standin = body.get("standin") if isinstance(body.get("standin"), (int, float)) else None
            # Kalshi's price right now, fetched here so the call is priced at the moment of the click
            m = current_market()
            made = time.time()
            if not m:
                return self.send_json({"error": "Kalshi price unavailable · try again"}, 502)
            open_ts, close_ts = iso_ts(m["open_time"]), iso_ts(m["close_time"])
            if body.get("window") is not None and int(body["window"]) // 1000 != open_ts:
                return self.send_json({"error": "That window just ended · try again"}, 409)
            conn = store.connect()
            try:
                old = conn.execute("SELECT call FROM calls WHERE open_ts = ?", (open_ts,)).fetchone()
                if old:
                    return self.send_json({"error": f"Already called {old[0].upper()} here", "locked": True}, 409)
                conn.execute("INSERT INTO calls (open_ts, close_ts, ticker, call, made_ts, secs_left, yes_bid, yes_ask, target, standin) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (open_ts, close_ts, m["ticker"], call, made, close_ts - made,
                              cents(m, "yes_bid"), cents(m, "yes_ask"), num(m.get("floor_strike")), standin))
                conn.commit()
                data = store.calls_payload(conn)
            finally:
                conn.close()
            self.send_json(data)
        except Exception as e:
            self.send_json({"error": f"Couldn't save ({type(e).__name__}) · try again"}, 500)

    def calls_get(self):
        import store
        if not os.path.exists(store.DB_PATH):
            return self.send_json({"cols": store.CALL_COLS, "rows": [], "fee_rate": store.FEE_RATE})
        try:
            conn = store.connect()
            try:
                # results normally come from the recorder; if it isn't running, ask Kalshi directly
                for open_ts, ticker in store.fill_call_results(conn)[:5]:
                    if open_ts + 15 * 60 > time.time() or not ticker:
                        continue
                    try:
                        m = kalshi_get(f"{KALSHI}/{urllib.parse.quote(ticker)}").get("market") or {}
                    except Exception:
                        break      # Kalshi unreachable: try again on the next refresh
                    if m.get("result") in ("yes", "no"):
                        conn.execute("UPDATE calls SET result = ?, settle_value = ? WHERE open_ts = ?",
                                     (m["result"], num(m.get("expiration_value")), open_ts))
                        conn.commit()
                data = store.calls_payload(conn)
            finally:
                conn.close()
            self.send_json(data)
        except Exception as e:
            self.send_json({"error": type(e).__name__}, 500)

    def calls_csv(self):
        import store
        conn = store.connect()
        try:
            body = store.calls_csv(conn).encode()
        finally:
            conn.close()
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="my-calls-{time.strftime("%Y-%m-%d")}.csv"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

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
