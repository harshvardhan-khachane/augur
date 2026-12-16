"""Web UI + JSON API. `augur serve` → http://127.0.0.1:2847"""
from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path

import hashlib
import hmac
import secrets
from urllib.parse import parse_qs

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import config, llmqueue, store
from .nlp.signals import LABELS
from .sources import LABELS as SRC_LABELS
from .sources import REGISTRY, default_sources

WEB = Path(__file__).parent / "web"
app = FastAPI(title="augur", docs_url="/api/docs", redoc_url=None)
app.mount("/static", StaticFiles(directory=WEB), name="static")

_jobs: dict[int, threading.Thread] = {}
_jobs_lock = threading.Lock()
MAX_SHARED_JOBS = 2  # in share mode: friends can't queue up more than this many scans at once
_cancels: dict[int, llmqueue.CancelToken] = {}  # per project: takes its queued LLM write-up out of line
_asks: dict[str, dict] = {}  # Ask questions waiting for or answered by the LLM, polled by the UI
_asks_lock = threading.Lock()
MAX_PENDING_ASKS = 6


# --------------------------------------------------------------------------- share mode (public link)
# When `share_password` is set, every page and API call needs the password (a signed cookie after login),
# and admin actions (settings, delete) are disabled over HTTP: they stay available from the CLI on the laptop.
def _secret() -> bytes:
    path = config.DATA / "secret.key"
    try:
        return bytes.fromhex(path.read_text().strip())
    except (OSError, ValueError):
        key = secrets.token_bytes(32)
        config.DATA.mkdir(parents=True, exist_ok=True)
        path.write_text(key.hex())
        return key


def _auth_token() -> str:
    return hmac.new(_secret(), str(config.get("share_password")).encode(), hashlib.sha256).hexdigest()


def share_mode() -> bool:
    return bool(config.get("share_password"))


LOGIN_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>augur — sign in</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0b0b;color:#efefef;
font:15px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif}form{background:#131313;border:1px solid rgba(255,255,255,.1);border-radius:14px;
padding:28px;width:min(360px,90vw);display:grid;gap:12px}h1{margin:0;font-size:22px}p{margin:0;color:#9c9c9c;font-size:13px}
input{background:#191919;border:1px solid rgba(255,255,255,.16);border-radius:8px;height:44px;padding:0 12px;color:#efefef;font:inherit;font-size:16px}
button{height:40px;border:0;border-radius:8px;background:#efefef;color:#0b0b0b;font-weight:600;font:inherit;cursor:pointer}
.err{color:#eb6263}</style></head><body><form method="post" action="/login"><h1>augur</h1><p>Market research engine. Enter the access code you were given.</p>
__ERR__<input type="password" name="password" placeholder="access code" autofocus required><button>Enter</button></form></body></html>"""


@app.middleware("http")
async def _share_guard(request: Request, call_next):
    if not share_mode():
        return await call_next(request)
    path = request.url.path
    if path.startswith("/static/") or path == "/login":
        return await call_next(request)
    tok = request.cookies.get("augur_auth") or ""
    if not hmac.compare_digest(tok, _auth_token()):
        if path.startswith("/api/"):
            return JSONResponse({"error": "login required"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    if path.startswith("/api/config") or request.method == "DELETE":
        return JSONResponse({"error": "settings and deleting are disabled on the shared link; use the CLI on the laptop"}, status_code=403)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return HTMLResponse(LOGIN_HTML.replace("__ERR__", ""))


@app.post("/login")
async def login(request: Request):
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    pw = (form.get("password") or [""])[0]
    if share_mode() and hmac.compare_digest(pw.encode(), str(config.get("share_password")).encode()):
        resp = RedirectResponse("/", status_code=303)
        https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
        resp.set_cookie("augur_auth", _auth_token(), max_age=30 * 86400, httponly=True, samesite="lax", secure=https)
        return resp
    time.sleep(1.0)  # slow down guessing
    return HTMLResponse(LOGIN_HTML.replace("__ERR__", '<p class="err">Wrong access code.</p>'), status_code=401)


def _start(pid: int, target, *args, llm_task: bool = False, **kw):
    """Run a project job in a thread. With llm_task, the job gets a cancel token so its LLM step can be
    taken out of the queue while it waits (POST /api/projects/{pid}/llm/cancel)."""
    with _jobs_lock:
        t = _jobs.get(pid)
        if t and t.is_alive():
            raise HTTPException(409, "a job is already running for this project")
        if share_mode() and sum(1 for j in _jobs.values() if j.is_alive()) >= MAX_SHARED_JOBS:
            raise HTTPException(429, f"the laptop is already running {MAX_SHARED_JOBS} scans — try again in a few minutes")
        _cancels.pop(pid, None)
        if llm_task:
            kw["cancel"] = _cancels[pid] = llmqueue.CancelToken()

        def runner():
            try:
                target(*args, **kw)
            except Exception as e:  # noqa: BLE001
                store.emit(pid, "error", f"{type(e).__name__}: {e}", "error", {"trace": traceback.format_exc()[-1500:]})
                store.set_status(pid, "error")

        t = threading.Thread(target=runner, daemon=True, name=f"augur-{pid}")
        _jobs[pid] = t
        t.start()


def _busy(pid: int) -> bool:
    t = _jobs.get(pid)
    return bool(t and t.is_alive())


def _proj(pid: int) -> dict:
    p = store.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    return p


@app.on_event("startup")
def _warm_stack():
    if config.get("stack_autostart"):
        from . import stackctl
        threading.Thread(target=stackctl.ensure_up, kwargs={"wait": 180}, daemon=True).start()


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- meta
@app.get("/api/meta")
def meta():
    from .llm import status as llm_status
    from .nlp.classify import head, laya_status
    from .scrape import firecrawl_available
    from .sources import reddit
    from .sources.web import search_backend

    h = head()
    return {
        "markets": [{"code": k, "name": v["name"], "currency": v["currency"]} for k, v in config.MARKETS.items()],
        "depths": list(config.DEPTHS),
        "sources": [{"id": s, "label": SRC_LABELS[s], "available": s != "reddit" or reddit.configured(),
                     "default": s in default_sources()} for s in REGISTRY],
        "labels": LABELS,
        "engines": {"llm": llm_status(1.5), "laya": laya_status(), "firecrawl": firecrawl_available(),
                    "search": search_backend(), "head": {"n": h["n"], "acc": h.get("acc")} if h else None},
        "labels_count": store.one("SELECT COUNT(*) n FROM labels")["n"],
        "port": config.get("port"),
        "shared": share_mode(),
        "llm_queue": llmqueue.snapshot(),
    }


@app.get("/api/llm/queue")
def llm_queue():
    """Who is using the LLM and who is waiting (one LLM task runs at a time)."""
    return llmqueue.snapshot()


@app.get("/api/doctor")
def doctor():
    from .doctor import run_checks

    return run_checks()


@app.get("/api/config")
def get_config():
    return config.all_settings()


@app.post("/api/config")
def set_config(body: dict = Body(...)):
    for k, v in body.items():
        if k not in config.DEFAULTS:
            raise HTTPException(400, f"unknown key {k}")
        if k in config.SECRET_KEYS and isinstance(v, str) and v.startswith("•••"):
            continue  # masked value echoed back: unchanged
        config.set_value(k, v)
    return config.all_settings()


# --------------------------------------------------------------------------- projects
@app.get("/api/projects")
def projects():
    rows = store.list_projects()
    for r in rows:
        s = r.pop("summary") or {}
        r["stats"] = s.get("stats", {})
        r["top_theme"] = s.get("top_theme")
        r["top_score"] = s.get("top_score")
        r["busy"] = _busy(r["id"])
    return rows


@app.post("/api/projects")
def create(body: dict = Body(...)):
    from .pipeline import scan

    query = (body.get("query") or "").strip()
    mode = body.get("mode") or "deep"
    if mode == "deep" and not query:
        raise HTTPException(400, "topic required")
    market = (body.get("market") or "global").lower()
    depth = body.get("depth") or "standard"
    sources = [s for s in (body.get("sources") or []) if s in REGISTRY]
    kws = [k.strip() for k in (body.get("keywords") or []) if k.strip()]
    pid = store.create_project(query, mode, market, depth, sources, kws)
    llm_flag = body.get("llm")
    _start(pid, scan, pid, enrich=llm_flag, llm_task=True)
    return {"id": pid}


@app.get("/api/projects/{pid}")
def project(pid: int):
    p = _proj(pid)
    s = dict(p.get("summary") or {})
    ents = s.pop("entities", {}) or {}
    s["serp"] = (ents.get("serp") or [])[:30]
    p["summary"] = s
    p["busy"] = _busy(pid)
    p["market_info"] = config.market(p["market"])
    return p


@app.delete("/api/projects/{pid}")
def delete(pid: int):
    _proj(pid)
    if _busy(pid):
        raise HTTPException(409, "project is busy")
    store.delete_project(pid)
    return {"ok": True}


@app.post("/api/projects/{pid}/refresh")
def refresh(pid: int, body: dict = Body(default={})):
    from .pipeline import scan

    _proj(pid)
    _start(pid, scan, pid, enrich=body.get("llm"), llm_task=True)
    return {"ok": True}


@app.post("/api/projects/{pid}/reanalyze")
def reanalyze(pid: int):
    from .pipeline import analyze_project

    _proj(pid)
    _start(pid, analyze_project, pid)
    return {"ok": True}


@app.post("/api/projects/{pid}/enrich")
def enrich(pid: int, body: dict = Body(default={})):
    from .pipeline import enrich_project

    _proj(pid)
    ahead = llmqueue.pending()
    _start(pid, enrich_project, pid, top=int(body.get("top") or 3), autostart=True, llm_task=True)
    return {"ok": True, "ahead": ahead}


@app.post("/api/projects/{pid}/llm/cancel")
def cancel_llm(pid: int):
    """Take this project's LLM write-up out of the queue while it waits; its scan results are kept."""
    p = _proj(pid)
    tok = _cancels.get(pid)
    if not tok or not _busy(pid) or p["status"] != "waiting":
        raise HTTPException(409, "nothing from this project is waiting for the LLM")
    if not llmqueue.cancel(tok):
        raise HTTPException(409, "too late: the LLM has already started on this write-up")
    return {"ok": True}


@app.get("/api/projects/{pid}/events")
def events(pid: int, after: int = 0):
    return {"events": store.events_after(pid, after), "busy": _busy(pid), "status": (store.get_project(pid) or {}).get("status")}


@app.get("/api/projects/{pid}/themes")
def themes(pid: int):
    from .pipeline import load_themes

    return load_themes(pid)


@app.get("/api/projects/{pid}/ideas")
def ideas(pid: int):
    from .pipeline import load_ideas

    return load_ideas(pid)


@app.get("/api/projects/{pid}/competitors")
def competitors(pid: int):
    from .pipeline import load_competitors

    return load_competitors(pid)


DOC_FIELDS = "id, source, kind, url, title, text, author, community, score, comments, rating, created_at, relevance, signal, signal_conf, probs, intensity, wtp, sentiment, flags, theme_id, user_label"


@app.get("/api/projects/{pid}/docs")
def docs(pid: int, q: str = "", signal: str = "", source: str = "", theme: int = 0, sort: str = "signal",
         limit: int = Query(50, le=500), offset: int = 0, demand: bool = False, relevant: bool = True):
    where, params = ["d.project_id=?"], [pid]
    if signal:
        where.append("d.signal=?")
        params.append(signal)
    if demand:
        where.append("d.signal IN ('pain','wish','ask','switch','wtp')")
    if source:
        where.append("d.source=?")
        params.append(source)
    if theme:
        where.append("d.theme_id=?")
        params.append(theme)
    if relevant and not theme:
        from .nlp.embed import rel_threshold

        where.append("(d.relevance IS NULL OR d.relevance>=?)")
        params.append(rel_threshold())
    order = {"signal": "d.pain DESC, d.score DESC", "engagement": "d.score + 2*d.comments DESC", "recent": "d.created_at DESC",
             "intensity": "d.intensity DESC", "uncertain": "d.signal_conf ASC"}.get(sort, "d.pain DESC")
    cols = ", ".join("d." + c.strip() for c in DOC_FIELDS.split(","))
    if q.strip():
        import re

        terms = " ".join(f'"{w}"' for w in re.findall(r"\w+", q))
        if not terms:
            return {"total": 0, "docs": []}
        sql = f"FROM docs_fts f JOIN docs d ON d.id=f.rowid WHERE docs_fts MATCH ? AND {' AND '.join(where)}"
        params = [terms, *params]
        order = "rank"
    else:
        sql = f"FROM docs d WHERE {' AND '.join(where)}"
    total = store.one(f"SELECT COUNT(*) n {sql}", params)["n"]
    rows = store.q(f"SELECT {cols} {sql} ORDER BY {order} LIMIT ? OFFSET ?", (*params, limit, offset))
    for r in rows:
        r["probs"] = store.unJ(r["probs"], {})
        r["flags"] = store.unJ(r["flags"], [])
        r["text"] = r["text"][:1500]
    return {"total": total, "docs": rows}


@app.post("/api/docs/{doc_id}/label")
def label(doc_id: int, body: dict = Body(...)):
    lab = body.get("label")
    d = store.one("SELECT uid, text FROM docs WHERE id=?", (doc_id,))
    if not d:
        raise HTTPException(404)
    if lab is None:
        store.run("UPDATE docs SET user_label=NULL WHERE id=?", (doc_id,))
        store.run("DELETE FROM labels WHERE doc_uid=?", (d["uid"],))
        return {"ok": True}
    if lab not in LABELS:
        raise HTTPException(400, "bad label")
    store.run("UPDATE docs SET user_label=?, signal=? WHERE id=?", (lab, lab, doc_id))
    store.run("INSERT INTO labels(doc_uid,text,label,created_at) VALUES(?,?,?,?) ON CONFLICT(doc_uid) DO UPDATE SET label=excluded.label",
              (d["uid"], d["text"], lab, time.time()))
    return {"ok": True, "labels": store.one("SELECT COUNT(*) n FROM labels")["n"]}


@app.post("/api/train")
def train():
    from .nlp.classify import train_head

    return train_head()


@app.post("/api/projects/{pid}/ask")
def ask(pid: int, body: dict = Body(...)):
    from . import ideas as I
    from .llm import status
    from .search import evidence_search

    p = _proj(pid)
    question = (body.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "question required")
    ev = evidence_search(pid, question, 14)
    if not status()["ok"]:
        return {"answer": None, "evidence": ev, "error": "No LLM running — showing the most relevant evidence instead."}
    # The answer is written in the background once it's this question's turn in the LLM queue; the
    # evidence comes back now and the UI polls /api/asks/{id} for the answer and its place in line.
    now = time.time()
    with _asks_lock:
        for k in [k for k, a in _asks.items() if a["status"] in ("done", "cancelled") and now - a["at"] > 3600]:
            del _asks[k]
        if sum(1 for a in _asks.values() if a["status"] in ("waiting", "running")) >= MAX_PENDING_ASKS:
            raise HTTPException(429, f"{MAX_PENDING_ASKS} questions are already waiting for the LLM; try again in a minute")
        aid = secrets.token_hex(6)
        job = {"id": aid, "status": "waiting", "ahead": [], "answer": None, "error": None, "at": now,
               "cancel": llmqueue.CancelToken()}
        _asks[aid] = job

    def run():
        def on_wait(ahead):
            job["ahead"] = ahead

        end = "done"
        try:
            with llmqueue.slot(f'question on "{p["query"] or "Discover"}"', kind="ask", pid=pid, on_wait=on_wait,
                               cancel=job["cancel"]):
                job["status"], job["ahead"] = "running", []
                job["answer"] = I.ask(p, question, ev)
        except llmqueue.Cancelled:
            end = "cancelled"
        except Exception as e:  # noqa: BLE001
            job["error"] = str(e)
        finally:
            job["status"], job["ahead"], job["at"] = end, [], time.time()

    ahead = llmqueue.pending()  # before this question joins the queue
    threading.Thread(target=run, daemon=True, name=f"augur-ask-{aid}").start()
    return {"id": aid, "evidence": ev, "ahead": ahead}


@app.get("/api/asks/{aid}")
def ask_status(aid: str):
    job = _asks.get(aid)
    if not job:
        raise HTTPException(404, "unknown question (the server may have restarted); ask again")
    return {k: job[k] for k in ("id", "status", "ahead", "answer", "error")}


@app.post("/api/asks/{aid}/cancel")
def ask_cancel(aid: str):
    """Take a question out of the LLM queue while it waits. Only the browser that asked knows its id."""
    job = _asks.get(aid)
    if not job:
        raise HTTPException(404, "unknown question (the server may have restarted)")
    if job["status"] == "cancelled":
        return {"ok": True}
    if job["status"] != "waiting" or not llmqueue.cancel(job["cancel"]):
        raise HTTPException(409, "too late: the LLM has already started on this question"
                            if job["status"] != "done" else "this question is already answered")
    job["status"], job["ahead"] = "cancelled", []
    return {"ok": True}


@app.get("/api/projects/{pid}/export")
def export(pid: int, fmt: str = "md"):
    from .report import render

    p = _proj(pid)
    text = render(pid, fmt)
    media = {"md": "text/markdown", "html": "text/html", "json": "application/json"}[fmt]
    return PlainTextResponse(text, media_type=media + "; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="augur-{p["slug"]}.{fmt}"'})


@app.exception_handler(Exception)
def on_error(_, exc: Exception):
    return JSONResponse({"error": str(exc)}, status_code=500)
