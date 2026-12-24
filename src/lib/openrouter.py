"""Text from OpenRouter's free models, patiently.

Free models are slow and often rate-limited, and nobody is waiting: chat() goes
through the model list, and through the whole list again up to RETRIES more
times with growing pauses, until an answer passes `accept` or the time budget
is used up. None = the caller uses its fixed wording; a post never fails on this.

Env: OPENROUTER_API_KEY; optional OPENROUTER_MODELS (comma-separated, in order),
OPENROUTER_TIMEOUT_S (one answer), OPENROUTER_BUDGET_S (everything together).
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Callable

import requests

URL = "https://openrouter.ai/api/v1/chat/completions"
MODELS = ("z-ai/glm-5.3:free,nvidia/nemotron-3.5-super-vl:free,google/gemma-4-31b-it:free,"
          "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free,openrouter/free")
RETRIES = 3                     # full passes after the first one
PAUSES = (10, 30, 60)           # seconds before each of them


def _log(event: str, **kw) -> None:
    print(json.dumps({"event": f"openrouter_{event}", **kw}), file=sys.stderr, flush=True)


def _ask(key: str, model: str, system: str, user: str, timeout: float, max_tokens: int) -> str:
    # OpenRouter trickles keep-alive bytes while a model thinks, so requests' own
    # timeout (the gap between bytes) never fires; the deadline is checked per chunk.
    end = time.monotonic() + timeout
    body = b""
    with requests.post(URL, timeout=(10, min(timeout, 60)), stream=True,
                       headers={"Authorization": f"Bearer {key}"},
                       json={"model": model, "max_tokens": max_tokens, "temperature": 0.6,
                             "messages": [{"role": "system", "content": system},
                                          {"role": "user", "content": user}]}) as r:
        for chunk in r.iter_content(None):
            body += chunk
            if time.monotonic() > end:
                raise RuntimeError(f"no full answer in {timeout:.0f}s")
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} {body[:300].decode(errors='replace')}")
    text = (json.loads(body)["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise RuntimeError("empty answer")
    return text


def chat(system: str, user: str, *, accept: Callable[[str], Any] = lambda t: t, max_tokens: int = 4000,
         budget_s: float | None = None) -> Any | None:
    """accept(text) returns the value to use, or raises ValueError saying what is wrong."""
    key = (os.getenv("OPENROUTER_API_KEY") or "").strip().strip("\"'")
    if not key:
        return None
    models = [m.strip() for m in (os.getenv("OPENROUTER_MODELS") or MODELS).split(",") if m.strip()]
    timeout = float(os.getenv("OPENROUTER_TIMEOUT_S") or 150)
    end = time.monotonic() + (budget_s or float(os.getenv("OPENROUTER_BUDGET_S") or 420))
    for n in range(RETRIES + 1):
        if n:
            if time.monotonic() + PAUSES[n - 1] > end:
                break
            time.sleep(PAUSES[n - 1])
        for model in models:
            left = end - time.monotonic()
            if left < 5:
                break
            t0 = time.monotonic()
            try:
                out = accept(_ask(key, model, system, user, min(timeout, left), max_tokens))
                _log("ok", model=model, seconds=round(time.monotonic() - t0), round=n)
                return out
            except (requests.RequestException, RuntimeError, ValueError, KeyError, IndexError, TypeError) as e:
                _log("failed", model=model, seconds=round(time.monotonic() - t0), round=n,
                     error=f"{type(e).__name__}: {e}"[:220])
    _log("gave_up")
    return None


def parse_json(text: str) -> dict:
    """The JSON object in an answer, with or without prose or a code fence around it."""
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e < s:
        raise ValueError("no JSON")
    out = json.loads(text[s:e + 1])
    if not isinstance(out, dict):
        raise ValueError("not a JSON object")
    return out
