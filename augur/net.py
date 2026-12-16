"""Polite HTTP: shared client, per-host pacing, retries with backoff, and a disk cache.

Re-running a scan within `cache_ttl_hours` is nearly free and doesn't hammer anyone's API.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import zlib
from urllib.parse import urlencode, urlparse

import httpx

from . import config

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# minimum seconds between requests to a host
HOST_PACE = {
    "api.github.com": 2.2,
    "hn.algolia.com": 0.15,
    "api.stackexchange.com": 0.4,
    "itunes.apple.com": 0.6,
    "html.duckduckgo.com": 2.0,
    "www.bing.com": 1.5,
    "news.google.com": 0.8,
    "oauth.reddit.com": 1.1,
    "play.google.com": 0.6,
}


class FetchError(Exception):
    pass


class _Cache:
    def __init__(self):
        self._lock = threading.Lock()
        config.DATA.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(config.CACHE_DB, check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS http(key TEXT PRIMARY KEY, ts REAL, status INT, body BLOB, ctype TEXT)")
        self.db.commit()

    def get(self, key: str, ttl: float):
        with self._lock:
            r = self.db.execute("SELECT ts,status,body,ctype FROM http WHERE key=?", (key,)).fetchone()
        if r and time.time() - r[0] < ttl:
            return r[1], zlib.decompress(r[2]).decode("utf-8", "replace"), r[3]
        return None

    def put(self, key: str, status: int, body: str, ctype: str):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO http VALUES(?,?,?,?,?)",
                            (key, time.time(), status, zlib.compress(body.encode("utf-8", "replace")), ctype))
            self.db.commit()


class Net:
    def __init__(self):
        self.client = httpx.Client(
            headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
            timeout=httpx.Timeout(25.0, connect=10.0),
            follow_redirects=True,
            http2=False,
        )
        self.cache = _Cache()
        self._host_lock: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._guard = threading.Lock()
        self.requests = 0
        self.cache_hits = 0

    def _pace(self, host: str):
        with self._guard:
            lock = self._host_lock.setdefault(host, threading.Lock())
        lock.acquire()
        try:
            gap = HOST_PACE.get(host, 0.3)
            wait = self._last.get(host, 0) + gap - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.time()
        finally:
            lock.release()

    def request(self, method: str, url: str, *, params: dict | None = None, headers: dict | None = None,
                data=None, json_body=None, ttl: float | None = None, retries: int = 3, timeout: float | None = None,
                cache: bool = True) -> tuple[int, str, str]:
        full = url + ("?" + urlencode(params, doseq=True) if params else "")
        ttl = config.get("cache_ttl_hours") * 3600 if ttl is None else ttl
        key = None
        if cache and method == "GET" and ttl > 0:
            key = hashlib.sha1(full.encode()).hexdigest()
            hit = self.cache.get(key, ttl)
            if hit:
                self.cache_hits += 1
                return hit
        host = urlparse(full).netloc
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            self._pace(host)
            try:
                self.requests += 1
                r = self.client.request(method, full, headers=headers, data=data, json=json_body,
                                        timeout=timeout or httpx.USE_CLIENT_DEFAULT)
            except httpx.HTTPError as e:
                last_exc = e
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                ra = r.headers.get("retry-after")
                delay = float(ra) if ra and ra.isdigit() else 2.0 * (2 ** attempt)
                time.sleep(min(delay, 30))
                continue
            body = r.text
            ctype = r.headers.get("content-type", "")
            if key and r.status_code == 200:
                self.cache.put(key, r.status_code, body, ctype)
            return r.status_code, body, ctype
        raise FetchError(f"{method} {host}: {last_exc or 'retries exhausted'}")

    def get(self, url: str, **kw) -> tuple[int, str, str]:
        return self.request("GET", url, **kw)

    def get_json(self, url: str, **kw):
        status, body, _ = self.get(url, **kw)
        if status != 200:
            raise FetchError(f"HTTP {status} from {urlparse(url).netloc}: {body[:160]}")
        try:
            return json.loads(body)
        except ValueError as e:
            raise FetchError(f"bad JSON from {urlparse(url).netloc}") from e

    def get_text(self, url: str, **kw) -> str:
        status, body, _ = self.get(url, **kw)
        if status != 200:
            raise FetchError(f"HTTP {status} from {urlparse(url).netloc}")
        return body


_net: Net | None = None
_net_lock = threading.Lock()


def net() -> Net:
    global _net
    with _net_lock:
        if _net is None:
            _net = Net()
    return _net
