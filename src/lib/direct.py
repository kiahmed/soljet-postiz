"""Reflex's own posting to X and its LinkedIn page, without Postiz.

The calls are the ones Postiz makes for us today (x.provider.ts, linkedin.provider.ts):
X is signed with OAuth 1.0a and media goes up in parts; LinkedIn media is uploaded,
waited for, then attached to /rest/posts. Keys come from Google Secret Manager, the
newest version each time a Keys is made, so a renewed key needs no redeploy.

What an answer means decides whether a post may be tried again:
  Rejected  the platform said no: nothing was posted
  Later     the platform said "not now" (429): nothing was posted, try again
  other     unclear, it may be out: never send it again
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

from src.lib.cloud_keys import LI_KEY, LI_ORG, LI_VERSION, X_KEYS, X_USER, YT_LOGIN, Keys, MissingKey, oauth1

X_API = "https://api.x.com/2/"
LI_API = "https://api.linkedin.com/rest/"
# exactly what Postiz asks for: a login with others would end the login of the other six pages
LI_SCOPES = {"openid", "profile", "w_member_social", "r_basicprofile", "rw_organization_admin",
             "w_organization_social", "r_organization_social"}
CHUNK = 1024 * 1024
EXPIRING_DAYS = 10


class Rejected(Exception):
    """The platform answered and refused: nothing was posted."""


class Later(Exception):
    """Too many requests: nothing was posted, a later try is fine."""


def _why(r) -> str:
    """The platform's words, without the request."""
    try:
        d = r.json()
        e = (d.get("errors") or [{}])[0] if isinstance(d, dict) else {}
        said = d.get("detail") or d.get("message") or e.get("message") or e.get("detail") or d.get("title")
    except (ValueError, AttributeError, IndexError):
        said = None
    return f"HTTP {r.status_code}: {str(said or r.text)[:200]}"


def _check(r):
    if r.status_code == 429:
        raise Later(_why(r))
    if 400 <= r.status_code < 500 and r.status_code != 408:
        raise Rejected(_why(r))
    if r.status_code >= 400:
        raise RuntimeError(_why(r))
    return r


def said(e: Exception) -> str:
    """An error for a log or a mail. A network error can hold the address it called, so only its name."""
    name = type(e).__name__
    return name if isinstance(e, requests.RequestException) else f"{name}: {str(e)[:250]}"


class X:
    name = "X"

    def __init__(self, keys: Keys):
        self.k = [keys.value(n) for n in X_KEYS]

    def _auth(self, method: str, url: str, query: dict) -> str:
        return oauth1(self.k, method, url, query)

    def call(self, method: str, path: str, *, query: dict | None = None, timeout: int = 60, **kw):
        url = X_API + path
        return requests.request(method, url, params=query, headers={"Authorization": self._auth(method, url, query or {})},
                                timeout=timeout, allow_redirects=False, **kw)

    def me(self):
        return self.call("GET", "users/me")

    def upload(self, data: bytes, kind: str, wait_s: float = 200) -> str:
        """kind: image/png | video/mp4. Nothing is public until the post is made."""
        mid = _check(self.call("POST", "media/upload/initialize", json={
            "media_type": kind, "total_bytes": len(data),
            "media_category": "tweet_video" if kind.startswith("video") else "tweet_image"})).json()["data"]["id"]
        for n, i in enumerate(range(0, len(data), CHUNK)):
            _check(self.call("POST", f"media/upload/{mid}/append", data={"segment_index": str(n)},
                             files={"media": ("part", data[i:i + CHUNK], "application/octet-stream")}))
        info = _check(self.call("POST", f"media/upload/{mid}/finalize")).json()["data"].get("processing_info")
        end = time.monotonic() + wait_s
        while info and info["state"] != "succeeded":
            pause = min(max(info.get("check_after_secs") or 1, 1), 30)
            if info["state"] == "failed":
                raise Rejected(f"X could not process the media: {str(info.get('error'))[:150]}")
            if time.monotonic() + pause > end:
                raise RuntimeError("X is still processing the media")
            time.sleep(pause)
            info = _check(self.call("GET", "media/upload", query={"command": "STATUS", "media_id": mid})
                          ).json()["data"].get("processing_info")
        return mid

    def post(self, text: str, media: str | None, alt: str = "", reply_to: str | None = None) -> tuple[str, str]:
        body = {"text": text, "made_with_ai": False, "paid_partnership": False, **({"media": {"media_ids": [media]}} if media else {}),
                **({"reply": {"in_reply_to_tweet_id": reply_to}} if reply_to else {})}
        pid = str(_check(self.call("POST", "tweets", json=body)).json()["data"]["id"])
        return pid, f"https://x.com/{os.environ.get('REFLEX_X_HANDLE') or 'i'}/status/{pid}"


_MENTION = re.compile(r"(@\[.+?\]\(urn:li:organization.+?\))")


def linkedin_text(text: str) -> str:
    """LinkedIn's "little text": its reserved characters escaped, real mentions kept (as Postiz does)."""
    return "".join(p if i % 2 else re.sub(r"([\\<>#~_|\[\]*(){}@])", r"\\\1", p)
                   for i, p in enumerate(_MENTION.split(text)))


class LinkedIn:
    name = "LinkedIn"
    owner = f"urn:li:organization:{LI_ORG}"

    def __init__(self, keys: Keys):
        self.token = keys.value(LI_KEY)

    def call(self, method: str, path: str, timeout: int = 60, **kw):
        return requests.request(method, LI_API + path, timeout=timeout, allow_redirects=False, headers={
            "Authorization": f"Bearer {self.token}", "LinkedIn-Version": LI_VERSION,
            "X-Restli-Protocol-Version": "2.0.0"}, **kw)

    def _put(self, url: str, data: bytes):
        if not re.match(r"https://([\w-]+\.)*linkedin\.com/", url):
            raise RuntimeError("LinkedIn gave an upload address that is not its own")
        return _check(requests.put(url, data=data, timeout=120, allow_redirects=False, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/octet-stream"}))

    def upload(self, data: bytes, kind: str, wait_s: float = 200) -> str:
        video = kind.startswith("video")
        what = "videos" if video else "images"
        ask = {"owner": self.owner, **({"fileSizeBytes": len(data), "uploadCaptions": False, "uploadThumbnail": False}
                                       if video else {})}
        v = _check(self.call("POST", f"{what}?action=initializeUpload", json={"initializeUploadRequest": ask})).json()["value"]
        urn = v["video" if video else "image"]
        if video:
            tags = [self._put(p["uploadUrl"], data[p["firstByte"]:p["lastByte"] + 1]).headers["etag"].strip('"')
                    for p in v["uploadInstructions"]]
            _check(self.call("POST", "videos?action=finalizeUpload", json={"finalizeUploadRequest": {
                "video": urn, "uploadToken": v.get("uploadToken") or "", "uploadedPartIds": tags}}))
        else:
            self._put(v["uploadUrl"], data)
        end = time.monotonic() + wait_s
        while True:
            s = _check(self.call("GET", f"{what}/{quote(urn, safe='')}")).json()
            if s.get("status") == "AVAILABLE":
                return urn
            if s.get("status") == "PROCESSING_FAILED":
                raise Rejected(f"LinkedIn could not process the media: {str(s.get('processingFailureReason'))[:150]}")
            if time.monotonic() + 4 > end:
                raise RuntimeError("LinkedIn is still processing the media")
            time.sleep(4)

    def post(self, text: str, media: str | None, alt: str = "", reply_to: str | None = None) -> tuple[str, str]:
        if reply_to:
            raise ValueError("no replies on LinkedIn")
        body = {"author": self.owner, "commentary": linkedin_text(text), "visibility": "PUBLIC",
                "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
                "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        if media:
            body["content"] = {"media": {"id": media}}      # no altText: Postiz sends none either
        r = _check(self.call("POST", "posts", json=body))
        urn = r.headers.get("x-restli-id")
        if not urn:
            raise RuntimeError("LinkedIn accepted the post without naming it")
        return urn, f"https://www.linkedin.com/feed/update/{urn}"


def youtube(keys: Keys):
    from src.lib.youtube import Shorts          # it uses this file's exceptions
    return Shorts(keys)


PLATFORMS = {"x": X, "linkedin": LinkedIn, "youtube_shorts": youtube}


class Direct:
    """The platforms for one pass; each key is read only when it is needed."""
    def __init__(self):
        self.keys, self._made = Keys(), {}

    def platform(self, ch: str):
        if ch not in self._made:
            self._made[ch] = PLATFORMS[ch](self.keys)
        return self._made[ch]

    def upload(self, ch: str, clip: Path, wait_s: float) -> str:
        return self.platform(ch).upload(Path(clip).read_bytes(), "video/mp4", wait_s)


# ------------------------------------------------------------------ credentials
def _state(status: str, reason: str | None = None, expires: datetime | None = None) -> dict:
    return {"status": status, "reason": reason, "expires_at": expires.isoformat(timespec="seconds") if expires else None}


def check_linkedin(keys: Keys, now: datetime, login: dict | None = None) -> dict:
    """`login`: when it ends and what it may do, asked by ops/reflex/copy_keys.py on the laptop
    (that needs the app's secret, which stays out of the cloud), for one secret version."""
    r = LinkedIn(keys).call("GET", f"organizations/{LI_ORG}", timeout=30)
    if r.status_code == 401:
        return _state("expired", "LinkedIn no longer accepts the login; reconnect it")
    if r.status_code == 403:
        return _state("wrong_permissions", _why(r))
    if r.status_code != 200:
        return _state("unknown", f"the check failed ({_why(r)})")
    if not login or login.get("secret_version") != keys.version(LI_KEY):
        return _state("ok", "it works; its end date isn't known")
    odd = scope_problem(login["scopes"])
    ends = datetime.fromisoformat(login["expires_at"])
    if odd:
        return _state("wrong_permissions", odd, ends)
    days = (ends - now).total_seconds() / 86400
    if days <= EXPIRING_DAYS:
        return _state("expiring", f"ends in {max(0, int(days))} days", ends)
    return _state("ok", None, ends)


def introspect(client_id: str, client_secret: str, token: str) -> dict:
    """{expires_at, scopes} from LinkedIn itself. Laptop only. Raises when the login is no longer active."""
    r = requests.post("https://www.linkedin.com/oauth/v2/introspectToken", timeout=30, allow_redirects=False,
                      data={"client_id": client_id, "client_secret": client_secret, "token": token})
    if r.status_code != 200:
        raise RuntimeError(f"LinkedIn answered HTTP {r.status_code}")
    d = r.json()
    if not d.get("active"):
        raise RuntimeError(f"LinkedIn says this login is {d.get('status') or 'not active'}")
    return {"expires_at": datetime.fromtimestamp(int(d["expires_at"]), timezone.utc).isoformat(timespec="seconds"),
            "scopes": sorted(set(re.split(r"[,\s]+", d.get("scope") or "")) - {""})}


def scope_problem(scopes) -> str | None:
    have = set(scopes)
    parts = [f"{word} {', '.join(sorted(x))}" for word, x in (("missing", LI_SCOPES - have), ("extra", have - LI_SCOPES)) if x]
    return "; ".join(parts) or None


def check_x(keys: Keys, now: datetime) -> dict:
    r = X(keys).me()
    if r.status_code == 401:
        return _state("expired", "X no longer accepts the keys")
    if r.status_code != 200:
        return _state("unknown", f"the check failed ({_why(r)})")
    if str(r.json()["data"]["id"]) != X_USER:
        return _state("wrong_permissions", "these keys belong to another X account")
    if "write" not in r.headers.get("x-access-level", "write"):
        return _state("wrong_permissions", "these keys can read but not post")
    return _state("ok")


def check_youtube(keys: Keys, now: datetime) -> dict:
    """This login has no end date; Google can still end it (password change, access removed)."""
    from src.lib.youtube import LoginEnded
    try:
        youtube(keys).yt.ready()
    except LoginEnded as e:
        return _state("expired", f"YouTube no longer accepts the login; sign in again ({e})")
    return _state("ok")


def credentials(old: dict, now: datetime, login: dict | None = None) -> dict:
    """status/credentials.json. Asks a platform once a day, or when its key changed. Never holds a key."""
    out = {}
    for ch, name, check in (("linkedin", LI_KEY, lambda k, n: check_linkedin(k, n, login)), ("x", X_KEYS[2], check_x),
                            ("youtube_shorts", YT_LOGIN, check_youtube)):
        keys, was = Keys(), (old.get("channels") or {}).get(ch) or {}
        try:
            version = keys.version(name)
            fresh = was.get("checked_at") and (now - datetime.fromisoformat(was["checked_at"])).total_seconds() < 86000
            known = ch != "linkedin" or bool(was.get("expires_at")) == bool(login and login.get("secret_version") == version)
            if was.get("secret_version") == version and fresh and known and was["status"] != "unknown":
                out[ch] = was
                continue
            out[ch] = {**check(keys, now), "secret_version": version}
        except MissingKey as e:
            out[ch] = {**_state("missing", str(e)), "secret_version": None}
        except Exception as e:  # noqa: BLE001 - the check must never stop a pass; the message could hold a request
            out[ch] = {**_state("unknown", f"the check failed ({type(e).__name__})"), "secret_version": was.get("secret_version")}
        out[ch]["checked_at"] = now.isoformat(timespec="seconds")
    return {"schema": "soljet.credentials/v1", "at": now.isoformat(timespec="seconds"), "channels": out}
