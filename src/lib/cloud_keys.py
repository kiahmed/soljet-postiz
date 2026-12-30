"""Reflex's keys from Google Secret Manager, and X's request signature. Reads keys only: nothing
here calls X or LinkedIn, so the comments fetch (bin/inbox.py) can use it and still be unable to post."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from urllib.parse import quote

X_USER = "2105475794445164544"              # Reflex's X account, whatever its handle is
LI_KEY = "reflex-linkedin-access-token"
LI_ORG = "146668203"                        # the Reflex page
LI_VERSION = "202611"                       # LinkedIn keeps a version for about a year
X_KEYS = ("reflex-x-api-key", "reflex-x-api-secret", "reflex-x-access-token", "reflex-x-access-secret")

YT_APP = "social-publisher-youtube-client"  # our uploader app, the same for every product: {client_id, client_secret}
YT_LOGIN = "reflex-youtube-login"           # one per channel: {channel_id, refresh_token}
YT_CHANNEL = "UC0S07cPNAvgeub2p7o6YRDw"     # Reflex Trades


class MissingKey(Exception):
    """A key is not in Secret Manager, or this service may not read it."""


class Keys:
    """The newest version of each secret, read once per Keys."""
    def __init__(self):
        self._seen: dict[str, tuple[str, str]] = {}
        self._session = None

    def _get(self, name: str) -> tuple[str, str]:
        if name not in self._seen:
            if self._session is None:
                import google.auth
                from google.auth.transport.requests import AuthorizedSession
                creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                self._session = AuthorizedSession(creds)
            r = self._session.get(f"https://secretmanager.googleapis.com/v1/projects/{os.environ['GCP_PROJECT']}"
                                  f"/secrets/{name}/versions/latest:access", timeout=20)
            if r.status_code in (400, 403, 404):
                raise MissingKey(f"{name} is not set")
            r.raise_for_status()
            d = r.json()
            value = base64.b64decode(d["payload"]["data"]).decode().strip()
            if not value or re.search(r"\s", value):
                raise MissingKey(f"{name} is empty or not a key")
            self._seen[name] = value, d["name"].rsplit("/", 1)[1]
        return self._seen[name]

    def value(self, name: str) -> str:
        return self._get(name)[0]

    def version(self, name: str) -> str:
        return self._get(name)[1]


def _pct(s) -> str:
    return quote(str(s), safe="-._~")


def oauth1(k: list[str], method: str, url: str, query: dict) -> str:
    """X's OAuth 1.0a header; k = X_KEYS' values. A JSON or multipart body is not part of the
    signature; the query is."""
    key, secret, token, token_secret = k
    o = {"oauth_consumer_key": key, "oauth_nonce": secrets.token_hex(16), "oauth_signature_method": "HMAC-SHA1",
         "oauth_timestamp": str(int(time.time())), "oauth_token": token, "oauth_version": "1.0"}
    pairs = "&".join(f"{a}={b}" for a, b in sorted((_pct(a), _pct(b)) for a, b in {**o, **query}.items()))
    base = "&".join(_pct(p) for p in (method, url, pairs))
    o["oauth_signature"] = base64.b64encode(hmac.new(f"{_pct(secret)}&{_pct(token_secret)}".encode(), base.encode(),
                                                     hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_pct(a)}="{_pct(b)}"' for a, b in sorted(o.items()))
