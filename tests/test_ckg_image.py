"""Patient fetch of CKG's on-demand images: `.venv/bin/python tests/test_ckg_image.py`."""
import sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.lib import ckg_image

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 5000
state = {"n": 0, "mode": "ok"}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        state["n"] += 1
        n, mode = state["n"], state["mode"]
        if mode == "5xx_twice" and n <= 2:
            self.send_response(503); self.end_headers(); return
        if mode == "slow_first" and n == 1:
            time.sleep(1.2)            # longer than the client's timeout: a cold-start stall
        if mode == "html":
            body, ctype = b"<html>not found</html>", "text/html"
        else:
            body, ctype = PNG, "image/png"
        self.send_response(200); self.send_header("Content-Type", ctype); self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}/card-img/X.png"
nosleep = lambda s: None          # noqa: E731 — don't really wait between attempts in the test

state.update(n=0, mode="5xx_twice")
assert ckg_image.fetch_png(url, attempts=4, timeout=2, sleep=nosleep) == PNG and state["n"] == 3     # retried past two 503s

state.update(n=0, mode="slow_first")
assert ckg_image.fetch_png(url, attempts=3, timeout=0.4, sleep=nosleep) == PNG and state["n"] >= 2   # first reply too slow -> re-check

state.update(n=0, mode="html")
assert ckg_image.fetch_png(url, attempts=3, timeout=2, sleep=nosleep) is None and state["n"] == 3    # never an HTML body as an image

state.update(n=0, mode="ok")
assert ckg_image.fetch_png(url, attempts=3, timeout=2, sleep=nosleep) == PNG and state["n"] == 1     # happy path: one request
assert ckg_image.fetch_png("http://127.0.0.1:1/x.png", attempts=2, timeout=0.5, sleep=nosleep) is None  # unreachable -> None, no raise
print("CKG IMAGE FETCH TESTS PASS")
