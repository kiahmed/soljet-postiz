"""Uploads to YouTube through our own app (Google project soljet-social-publisher), one login per channel.

A resumable upload: start() sends the text and gets an address, send() sends the clip there. The
video exists only once the whole clip has arrived, and the address can be asked how far it got, so
a lost answer is looked up instead of guessed. Exceptions mean the same as in src/lib/direct.py.
"""
from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

import requests

from src.lib.cloud_keys import YT_APP, YT_CHANNEL, YT_LOGIN, Keys
from src.lib.direct import Later, Rejected

TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3/"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
NOT_NOW = {"quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}


class LoginEnded(Later):
    """Not this video's fault: the channel has to be signed in again (ops/youtube_login.py)."""


def _reason(r) -> tuple[str, str]:
    try:
        e = r.json()["error"]
        why = (e.get("errors") or [{}])[0].get("reason", "")
        return why, f"HTTP {r.status_code}: {why}: {str(e.get('message'))[:200]}"
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return "", f"HTTP {r.status_code}"


def _check(r):
    if r.status_code < 400:
        return r
    why, said = _reason(r)
    if r.status_code == 401:
        raise LoginEnded(said)
    if r.status_code in (403, 429) or why in NOT_NOW:       # 403: the app or the account, not the video
        raise Later(said)
    if r.status_code < 500 and r.status_code != 408:
        raise Rejected(said)
    raise RuntimeError(said)


class YouTube:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str, channel_id: str):
        self._login = {"client_id": client_id, "client_secret": client_secret, "refresh_token": refresh_token,
                       "grant_type": "refresh_token"}
        self.channel_id = channel_id
        self._token, self._until = "", 0.0
        self.privacy: str | None = None         # of the last upload, as YouTube set it

    def _auth(self) -> dict:
        if not self._token or time.monotonic() > self._until:
            r = requests.post(TOKEN, data=self._login, timeout=30)
            if r.status_code in (400, 401):
                raise LoginEnded(f"HTTP {r.status_code}: {str(r.json().get('error'))[:80]}")
            if r.status_code != 200:
                raise RuntimeError(f"no access from Google: HTTP {r.status_code}")
            d = r.json()
            self._token, self._until = d["access_token"], time.monotonic() + int(d["expires_in"]) - 300
        return {"Authorization": f"Bearer {self._token}"}

    def get(self, path: str, **query) -> dict:
        return _check(requests.get(API + path, params=query, headers=self._auth(), timeout=30)).json()

    def ready(self) -> None:
        """The login works and is for the right channel."""
        mine = [c["id"] for c in self.get("channels", part="id", mine="true").get("items", [])]
        if mine != [self.channel_id]:
            raise LoginEnded("this login is for another channel; sign in again")

    def start(self, title: str, description: str, size: int, *, category: str, ai: bool, privacy: str = "public") -> str:
        """Nothing is on YouTube yet after this."""
        r = _check(requests.post(UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"}, timeout=60,
                                 headers={**self._auth(), "X-Upload-Content-Type": "video/mp4",
                                          "X-Upload-Content-Length": str(size)},
                                 json={"snippet": {"title": title, "description": description, "categoryId": category},
                                       "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False,
                                                  "containsSyntheticMedia": ai}}))
        to = urlsplit(r.headers["Location"])
        if to.scheme != "https" or not (to.hostname or "").endswith(".googleapis.com"):
            raise RuntimeError("the upload address is not Google's")
        return r.headers["Location"]

    def send(self, session: str, clip: bytes, wait_s: float = 110) -> tuple[str, str]:
        """(video id, link). After a lost answer YouTube is asked what arrived: the same address can
        only ever make one video."""
        size, at, lost, end = len(clip), 0, None, time.monotonic() + wait_s
        while (left := end - time.monotonic()) > 5:
            try:
                if lost is not None:
                    time.sleep(3)
                    r = requests.put(session, headers={"Content-Range": f"bytes */{size}"}, timeout=min(20, left))
                else:
                    r = requests.put(session, data=clip[at:], timeout=min(60, left), headers={
                        "Content-Type": "video/mp4", "Content-Range": f"bytes {at}-{size - 1}/{size}"})
                if r.status_code in (200, 201):
                    vid = r.json()["id"]
                    self.privacy = (r.json().get("status") or {}).get("privacyStatus")
                    return vid, f"https://www.youtube.com/shorts/{vid}"
            except (requests.RequestException, ValueError, KeyError) as e:
                lost = e
                continue
            if r.status_code == 308:            # incomplete: go on from there
                at = int(r.headers["Range"].rsplit("-", 1)[1]) + 1 if r.headers.get("Range") else 0
                lost = None if at < size else RuntimeError("everything arrived, no answer yet")
                if lost is None:
                    time.sleep(1)
                continue
            if lost is None:
                try:
                    _check(r)
                except RuntimeError as e:       # 5xx
                    lost = e
                    continue
            elif r.status_code >= 500 or r.status_code in (408, 429):
                continue
            break                               # after a lost answer a 4xx proves nothing
        raise RuntimeError(f"no clear answer from YouTube ({type(lost).__name__})")


class Shorts:
    """Reflex's channel, with the calls bin/gtm_buffer_poster.py makes on a direct channel."""
    def __init__(self, keys: Keys):
        app, login = json.loads(keys.value(YT_APP)), json.loads(keys.value(YT_LOGIN))
        self.yt = YouTube(app["client_id"], app["client_secret"], login["refresh_token"], YT_CHANNEL)

    def upload(self, data: bytes, kind: str, wait_s: float = 0) -> bytes:
        """Only checks the login: on YouTube, uploading is posting."""
        self.yt.ready()
        return data

    def post(self, text: str, media: bytes, *, category: str, ai: bool) -> tuple[str, str]:
        """text: the title, an empty line, the description."""
        title, _, description = text.partition("\n\n")
        try:
            session = self.yt.start(title, description, len(media), category=category, ai=ai)
        except (Later, Rejected):
            raise
        except Exception as e:  # noqa: BLE001 - no byte of the clip was sent, so there is no video
            raise Later(f"YouTube could not be reached ({type(e).__name__})") from None
        return self.yt.send(session, media)

    def note(self) -> str | None:
        """What the owner should know about the last post. It is up: never a reason to send it again."""
        return None if self.yt.privacy in ("public", None) else f"YouTube set it to {self.yt.privacy}, so nobody can find it"
