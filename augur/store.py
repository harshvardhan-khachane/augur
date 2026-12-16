"""SQLite storage shared by the CLI and the web server (WAL mode, one connection per thread)."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from typing import Any, Iterable

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY,
  slug TEXT UNIQUE,
  query TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'deep',
  market TEXT NOT NULL DEFAULT 'global',
  depth TEXT NOT NULL DEFAULT 'standard',
  sources TEXT,
  keywords TEXT,
  status TEXT NOT NULL DEFAULT 'new',
  created_at REAL, updated_at REAL,
  summary TEXT
);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY, project_id INTEGER, started_at REAL, finished_at REAL, status TEXT, stats TEXT
);
CREATE TABLE IF NOT EXISTS docs(
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL,
  run_id INTEGER,
  uid TEXT NOT NULL,
  source TEXT, kind TEXT, url TEXT, title TEXT, text TEXT,
  author TEXT, community TEXT,
  score REAL DEFAULT 0, comments INTEGER DEFAULT 0, rating REAL,
  created_at REAL, fetched_at REAL, lang TEXT, meta TEXT,
  relevance REAL, signal TEXT, signal_conf REAL, probs TEXT,
  pain REAL, intensity REAL, wtp REAL, sentiment REAL, flags TEXT,
  theme_id INTEGER, user_label TEXT, laya TEXT,
  UNIQUE(project_id, uid)
);
CREATE INDEX IF NOT EXISTS docs_project ON docs(project_id, signal);
CREATE INDEX IF NOT EXISTS docs_theme ON docs(theme_id);
CREATE TABLE IF NOT EXISTS emb_cache(key TEXT PRIMARY KEY, vec BLOB);
CREATE TABLE IF NOT EXISTS themes(
  id INTEGER PRIMARY KEY, project_id INTEGER, run_id INTEGER, rank INTEGER,
  label TEXT, keywords TEXT, size INTEGER, score REAL, confidence TEXT, breakdown TEXT,
  quotes TEXT, competitors TEXT, personas TEXT, timeline TEXT, sources TEXT, signals TEXT, prices TEXT, summary TEXT
);
CREATE TABLE IF NOT EXISTS competitors(
  id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, kind TEXT, url TEXT,
  mentions INTEGER, neg REAL, pos REAL, sentiment REAL, rating REAL, rating_count INTEGER,
  price TEXT, meta TEXT, complaints TEXT, praise TEXT
);
CREATE TABLE IF NOT EXISTS ideas(
  id INTEGER PRIMARY KEY, project_id INTEGER, theme_id INTEGER, rank INTEGER,
  title TEXT, score REAL, data TEXT, llm INTEGER DEFAULT 0, created_at REAL
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, project_id INTEGER, ts REAL, stage TEXT, level TEXT, message TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS events_project ON events(project_id, id);
CREATE TABLE IF NOT EXISTS labels(
  id INTEGER PRIMARY KEY, doc_uid TEXT, text TEXT, label TEXT, created_at REAL, UNIQUE(doc_uid)
);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(title, text, content='docs', content_rowid='id');
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialized = False


def conn() -> sqlite3.Connection:
    global _initialized
    c = getattr(_local, "conn", None)
    if c is None:
        config.DATA.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=OFF")
        with _init_lock:
            if not _initialized:
                c.executescript(SCHEMA)
                c.commit()
                _initialized = True
        _local.conn = c
    return c


def q(sql: str, params: Iterable = ()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, tuple(params)).fetchall()]


def one(sql: str, params: Iterable = ()) -> dict | None:
    r = conn().execute(sql, tuple(params)).fetchone()
    return dict(r) if r else None


def run(sql: str, params: Iterable = ()) -> int:
    c = conn()
    cur = c.execute(sql, tuple(params))
    c.commit()
    return cur.lastrowid


def many(sql: str, rows: list[tuple]) -> None:
    c = conn()
    c.executemany(sql, rows)
    c.commit()


def J(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def unJ(s: str | None, default=None):
    if not s:
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default


# --------------------------------------------------------------------------- projects
def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "project"
    base, i = s, 2
    while one("SELECT 1 FROM projects WHERE slug=?", (s,)):
        s = f"{base}-{i}"
        i += 1
    return s


def create_project(query: str, mode: str, market: str, depth: str, sources: list[str], keywords: list[str]) -> int:
    now = time.time()
    return run(
        "INSERT INTO projects(slug,query,mode,market,depth,sources,keywords,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (slugify(query or f"discover-{market}"), query, mode, market, depth, J(sources), J(keywords), "queued", now, now),
    )


def get_project(pid_or_slug) -> dict | None:
    if isinstance(pid_or_slug, int) or str(pid_or_slug).isdigit():
        p = one("SELECT * FROM projects WHERE id=?", (int(pid_or_slug),))
    else:
        p = one("SELECT * FROM projects WHERE slug=?", (pid_or_slug,))
        if not p:  # prefix match on slug
            p = one("SELECT * FROM projects WHERE slug LIKE ? ORDER BY id DESC", (f"{pid_or_slug}%",))
    if p:
        p["sources"] = unJ(p["sources"], [])
        p["keywords"] = unJ(p["keywords"], [])
        p["summary"] = unJ(p["summary"], {})
    return p


def list_projects() -> list[dict]:
    rows = q("SELECT id,slug,query,mode,market,depth,status,created_at,updated_at,summary FROM projects ORDER BY updated_at DESC")
    for r in rows:
        r["summary"] = unJ(r["summary"], {})
    return rows


def set_status(pid: int, status: str, summary: dict | None = None) -> None:
    if summary is None:
        run("UPDATE projects SET status=?, updated_at=? WHERE id=?", (status, time.time(), pid))
    else:
        run("UPDATE projects SET status=?, summary=?, updated_at=? WHERE id=?", (status, J(summary), time.time(), pid))


def delete_project(pid: int) -> None:
    c = conn()
    for t in ("docs", "themes", "competitors", "ideas", "events", "runs"):
        c.execute(f"DELETE FROM {t} WHERE project_id=?", (pid,))
    c.execute("DELETE FROM projects WHERE id=?", (pid,))
    c.commit()
    rebuild_fts()


def rebuild_fts() -> None:
    c = conn()
    c.execute("INSERT INTO docs_fts(docs_fts) VALUES('rebuild')")
    c.commit()


# --------------------------------------------------------------------------- events
def emit(pid: int, stage: str, message: str, level: str = "info", data: dict | None = None) -> None:
    run("INSERT INTO events(project_id,ts,stage,level,message,data) VALUES(?,?,?,?,?,?)",
        (pid, time.time(), stage, level, message, J(data or {})))


def events_after(pid: int, after_id: int = 0) -> list[dict]:
    rows = q("SELECT * FROM events WHERE project_id=? AND id>? ORDER BY id", (pid, after_id))
    for r in rows:
        r["data"] = unJ(r["data"], {})
    return rows


# --------------------------------------------------------------------------- docs
DOC_COLS = ("project_id", "run_id", "uid", "source", "kind", "url", "title", "text", "author", "community",
            "score", "comments", "rating", "created_at", "fetched_at", "lang", "meta")


def insert_docs(pid: int, run_id: int, docs: list) -> int:
    """Insert Doc objects; existing uids are refreshed (score/comments) but keep their user labels."""
    if not docs:
        return 0
    c = conn()
    before = c.total_changes
    now = time.time()
    rows = [(pid, run_id, d.uid, d.source, d.kind, d.url, d.title, d.text, d.author, d.community,
             float(d.score or 0), int(d.comments or 0), d.rating, d.created_at, now, d.lang, J(d.meta)) for d in docs]
    c.executemany(
        f"INSERT INTO docs({','.join(DOC_COLS)}) VALUES({','.join('?' * len(DOC_COLS))}) "
        "ON CONFLICT(project_id,uid) DO UPDATE SET score=excluded.score, comments=excluded.comments, run_id=excluded.run_id, "
        "text=CASE WHEN length(excluded.text)>length(docs.text) THEN excluded.text ELSE docs.text END",
        rows,
    )
    c.commit()
    return c.total_changes - before


def project_docs(pid: int, where: str = "", params: tuple = ()) -> list[dict]:
    rows = q(f"SELECT * FROM docs WHERE project_id=? {where}", (pid, *params))
    for r in rows:
        r["meta"] = unJ(r["meta"], {})
        r["flags"] = unJ(r["flags"], [])
        r["probs"] = unJ(r["probs"], {})
    return rows
