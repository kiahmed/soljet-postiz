"""Fetch CKG's on-demand images (`/card-img/<id>.png`, `/graph-img/<id>.png`) patiently.

CKG no longer stores card/graph PNGs: the route draws them on demand from live data. A COLD
service takes ~13-15 s on the first request (then ~0.2 s from cache), so a single short
request used to give up and the post went out without its picture. fetch_bytes() waits
(generous per-attempt timeout) and RE-CHECKS (retries with backoff), and returns None only after
every attempt failed — the caller then does NOT post (an attach channel waits for its image) and
the next scheduled fire tries again.
"""
from __future__ import annotations

import sys
import time
import urllib.request
from collections.abc import Callable

UA = "arboryx-daily/1.0"
MAX_BYTES = 15 * 1024 * 1024     # a poster is ~100-500 KB; never buffer an unbounded body


def is_image(data: bytes) -> bool:
    return bool(data) and (data[:8].startswith(b"\x89PNG") or data[:2] == b"\xff\xd8")


def fetch_bytes(url: str, *, attempts: int = 4, timeout: float = 45.0,
                backoff: tuple[float, ...] = (3.0, 6.0, 10.0),
                validate: Callable[[bytes], bool] | None = None,
                sleep: Callable[[float], None] = time.sleep, label: str = "image") -> bytes | None:
    """GET `url`; retry on timeout / HTTP error / failed validation. None if all attempts fail.
    Only http(s) URLs: urllib would also open file:// and ftp:// (the og:image fallback follows a URL
    the page gives us), which must never be read."""
    if not str(url).lower().startswith(("https://", "http://")):
        print(f"    [img] {label}: refusing non-http(s) URL", file=sys.stderr)
        return None
    for i in range(1, attempts + 1):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("response too large")
            if validate is None or validate(data):
                if i > 1:
                    print(f"    [img] {label}: ok on attempt {i}/{attempts} ({time.time() - t0:.1f}s)", file=sys.stderr)
                return data
            why = "not a valid image"
        except Exception as e:  # noqa: BLE001 — timeouts, DNS, 5xx, resets: all retryable
            why = f"{type(e).__name__}: {str(e)[:80]}"
        print(f"    [img] {label}: attempt {i}/{attempts} failed after {time.time() - t0:.1f}s — {why}", file=sys.stderr)
        if i < attempts:
            sleep(backoff[min(i - 1, len(backoff) - 1)])
    return None


def fetch_png(url: str, **kw) -> bytes | None:
    return fetch_bytes(url, validate=is_image, **kw)
