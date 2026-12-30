"""Sign one YouTube channel in to our own uploader app (Google project soljet-social-publisher).

  make reflex-youtube-key      (= python3 ops/youtube_login.py --handle @reflex_news_trades --store reflex-youtube-login)
      prints a Google link and waits for the answer on http://localhost:8791
  ... --answer 'http://localhost:8791/?state=...&code=...'
      when the browser runs on another device: the address it ended on

The app's own id and secret come from Secret Manager; the first time, --client <file from Google> puts them there.
The login is saved only when it belongs to --handle and allows uploading. Keys are never printed.
One app serves every product: each channel signs in once and has its own login.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ops.reflex.copy_keys import gcloud, put  # noqa: E402
from src.lib.cloud_keys import YT_APP  # noqa: E402

PENDING = Path.home() / ".cache/soljet-youtube-login.json"
PORT = 8791
BACK = f"http://localhost:{PORT}"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]


def private(path: Path, data: dict) -> None:
    """Readable by this user only, from the first byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(data, f)


def app(file: Path | None) -> dict:
    if file:
        c = json.loads(file.read_text())["installed"]
        put(YT_APP, json.dumps({k: c[k] for k in ("client_id", "client_secret")}, separators=(",", ":")))
    r = gcloud("secrets", "versions", "access", "latest", f"--secret={YT_APP}")
    if r.returncode:
        raise SystemExit(f"{YT_APP} is not in Secret Manager yet: run this once with --client")
    return json.loads(r.stdout)


def link(client_id: str, state: str, verifier: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": client_id, "redirect_uri": BACK, "response_type": "code", "scope": " ".join(SCOPES),
        "access_type": "offline", "prompt": "consent select_account", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})


def code_from(url: str, state: str) -> str:
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    if not hmac.compare_digest(q.get("state", ""), state):
        raise ValueError("this answer doesn't belong to this link")
    if q.get("error"):
        raise PermissionError(f"Google says: {q['error'][:80]}")
    return q["code"]


def finish(client: dict, code: str, verifier: str, handle: str) -> dict:
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "client_id": client["client_id"], "client_secret": client["client_secret"], "code": code,
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": BACK})
    d = r.json()
    if r.status_code != 200:
        raise RuntimeError(f"no login from Google: {d.get('error')}: {str(d.get('error_description'))[:150]}")
    missing = set(SCOPES) - set(d.get("scope", "").split())
    if missing:
        raise PermissionError(f"not every box was ticked, missing: {', '.join(s.rsplit('/', 1)[1] for s in missing)}")
    if not d.get("refresh_token"):
        raise RuntimeError("Google gave no lasting login")
    c = requests.get("https://www.googleapis.com/youtube/v3/channels", timeout=30, params={"part": "snippet", "mine": "true"},
                     headers={"Authorization": f"Bearer {d['access_token']}"})
    if c.status_code != 200:
        raise RuntimeError(f"channel check failed: HTTP {c.status_code}: {c.json().get('error', {}).get('message', '')[:200]}")
    mine = [(i["id"], i["snippet"]["title"], i["snippet"].get("customUrl", "")) for i in c.json().get("items", [])]
    if len(mine) != 1 or mine[0][2].lower() != handle.lower():
        raise PermissionError(f"wrong channel: {[(t, h) for _, t, h in mine]}, wanted {handle}")
    return {"channel_id": mine[0][0], "title": mine[0][1], "handle": mine[0][2], "refresh_token": d["refresh_token"]}


def main() -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--client", type=Path)
    a.add_argument("--handle", required=True)
    a.add_argument("--store", required=True, help="the secret that holds this channel's login")
    a.add_argument("--answer")
    a.add_argument("--minutes", type=float, default=120)
    a = a.parse_args()
    client = app(a.client)

    def take(url: str) -> str:
        p = json.loads(PENDING.read_text())
        d = finish(client, code_from(url, p["state"]), p["verifier"], a.handle)
        put(a.store, json.dumps({k: d[k] for k in ("channel_id", "refresh_token")}, separators=(",", ":")))
        PENDING.unlink()
        return f"{d['title']} ({d['handle']}) is signed in."
    if a.answer:
        print(take(a.answer))
        return 0
    p = {"state": secrets.token_urlsafe(24), "verifier": secrets.token_urlsafe(48)}
    private(PENDING, p)
    print(link(client["client_id"], p["state"], p["verifier"]), flush=True)
    done: list[str] = []

    class Answer(BaseHTTPRequestHandler):
        timeout = 20

        def log_message(self, *_):              # the address holds the code
            pass

        def do_GET(self):  # noqa: N802
            if not {"code", "error"} & parse_qs(urlsplit(self.path).query).keys():
                return self.send_error(404)
            try:
                said = take(self.path)
                done.append(said)
            except Exception as e:  # noqa: BLE001 - shown to the owner, who can open the link again
                said = f"Not signed in. {e}"
            print(said, flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"{said}\nYou can close this page.".encode())
    server, end = HTTPServer(("127.0.0.1", PORT), Answer), time.monotonic() + a.minutes * 60
    server.timeout = 5
    while not done and PENDING.exists() and time.monotonic() < end:
        server.handle_request()
    return 0 if done or not PENDING.exists() else 1


if __name__ == "__main__":
    sys.exit(main())
