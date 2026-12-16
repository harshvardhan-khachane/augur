"""Page → clean markdown. Uses a local Firecrawl if one is running, otherwise a built-in extractor.

Firecrawl (self-hosted, default http://127.0.0.1:3002) renders JS-heavy pages; the built-in path
(httpx + trafilatura) handles the static majority with no extra services.
"""
from __future__ import annotations

import threading
import time

from . import config
from .net import net

_fc_state: dict = {"ok": None, "checked": 0.0}
_fc_lock = threading.Lock()


def firecrawl_available(force: bool = False) -> bool:
    with _fc_lock:
        if not force and _fc_state["ok"] is not None and time.time() - _fc_state["checked"] < 60:
            return _fc_state["ok"]
        url = str(config.get("firecrawl_url") or "").rstrip("/")
        ok = False
        if url:
            try:
                status, body, _ = net().get(url + "/", ttl=0, retries=0, timeout=2.5, cache=False)
                ok = status < 500
            except Exception:  # noqa: BLE001
                ok = False
        _fc_state.update(ok=ok, checked=time.time())
        return ok


def _firecrawl(url: str, wait_ms: int = 0) -> dict | None:
    base = str(config.get("firecrawl_url")).rstrip("/")
    headers = {"Content-Type": "application/json"}
    if config.get("firecrawl_key"):
        headers["Authorization"] = f"Bearer {config.get('firecrawl_key')}"
    body = {"url": url, "formats": ["markdown"], "onlyMainContent": True, "timeout": 30000 + wait_ms}
    if wait_ms:
        body["waitFor"] = wait_ms  # JS-heavy pages render their content after "load"
    for path in ("/v2/scrape", "/v1/scrape"):
        try:
            status, text, _ = net().request("POST", base + path, json_body=body, headers=headers, retries=1,
                                            timeout=60 + wait_ms / 1000, cache=False)
        except Exception:  # noqa: BLE001
            continue
        if status == 404:
            continue
        if status != 200:
            return None
        import json
        try:
            d = json.loads(text).get("data") or {}
        except ValueError:
            return None
        md = d.get("markdown") or ""
        meta = d.get("metadata") or {}
        return {"url": url, "title": meta.get("title") or meta.get("ogTitle") or "", "markdown": md, "engine": "firecrawl"}
    return None


def _builtin(url: str) -> dict | None:
    try:
        status, html, ctype = net().get(url, retries=1, timeout=20)
    except Exception:  # noqa: BLE001
        return None
    if status != 200 or "html" not in (ctype or "html"):
        return None
    import trafilatura
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    md = trafilatura.extract(html, output_format="markdown", include_links=False, include_tables=True,
                             include_comments=False, favor_recall=True) or ""
    title = ""
    try:
        t = HTMLParser(html).css_first("title")
        title = t.text(strip=True) if t else ""
    except Exception:  # noqa: BLE001
        pass
    return {"url": url, "title": title, "markdown": md, "engine": "builtin"}


import re as _re

CHALLENGE = _re.compile(r"just a moment|checking your browser|attention required|verify you are human|access denied|"
                        r"enable javascript and cookies|captcha|cf-browser-verification", _re.I)


def _blocked(r: dict | None) -> bool:
    """Bot-challenge pages are not content. Skip them; never try to get around them."""
    return bool(r) and len(r.get("markdown") or "") < 3000 and bool(CHALLENGE.search((r.get("title") or "") + " " + (r.get("markdown") or "")[:600]))


def scrape(url: str) -> dict | None:
    best = None
    if firecrawl_available():
        r = _firecrawl(url)
        if _blocked(r):
            return None
        if r and len(r["markdown"]) < 1500:  # thin: probably rendered client-side; give it time and retry once
            r2 = _firecrawl(url, wait_ms=6000)
            if r2 and not _blocked(r2) and len(r2["markdown"]) > len(r["markdown"]):
                r = r2
        if r and len(r["markdown"]) >= 1500:
            return r
        best = r
    b = _builtin(url)
    if _blocked(b):
        b = None
    cands = [x for x in (best, b) if x and len(x.get("markdown") or "") > 200]
    return max(cands, key=lambda x: len(x["markdown"])) if cands else None
