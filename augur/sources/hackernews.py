"""Hacker News via the official Algolia API: stories, Ask HN, comments, and a quarterly mention trend."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from .base import PAIN_PHRASES, Ctx, Doc, clean_html, trim

API = "https://hn.algolia.com/api/v1/"
# hiring threads are job ads, not demand — they pollute every topic that touches work
JOB_THREAD = re.compile(r"who is hiring|who wants to be hired|seeking freelancer|freelancer\? seeking|hiring thread", re.I)
NAME = "hackernews"


def _search(ctx: Ctx, endpoint: str, **params) -> list[dict]:
    try:
        data = ctx.net.get_json(API + endpoint, params=params)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"hn: {e}", "warn")
        return []
    return data.get("hits", [])


def _doc(h: dict) -> Doc | None:
    tags = h.get("_tags") or []
    oid = h.get("objectID")
    created = h.get("created_at_i")
    if JOB_THREAD.search(h.get("story_title") or h.get("title") or ""):
        return None
    if "comment" in tags:
        text = clean_html(h.get("comment_text"))
        if len(text) < 40:
            return None
        return Doc(uid=f"hn:{oid}", source=NAME, kind="comment", url=f"https://news.ycombinator.com/item?id={oid}",
                   title=h.get("story_title") or "", text=trim(text, 3000), author=h.get("author") or "",
                   community="Hacker News", score=float(h.get("points") or 0), created_at=created,
                   meta={"story_id": h.get("story_id")})
    title = h.get("title") or ""
    body = clean_html(h.get("story_text"))
    kind = "ask" if "ask_hn" in tags else ("show" if "show_hn" in tags else "story")
    return Doc(uid=f"hn:{oid}", source=NAME, kind=kind, url=f"https://news.ycombinator.com/item?id={oid}",
               title=title, text=trim(f"{title}\n{body}".strip(), 3000), author=h.get("author") or "",
               community="Hacker News", score=float(h.get("points") or 0), comments=int(h.get("num_comments") or 0),
               created_at=created, meta={"link": h.get("url")})


def quarterly_trend(ctx: Ctx, term: str, quarters: int = 16) -> list[dict]:
    """Mentions per quarter (stories + comments) — a cheap proxy for how much a market is talked about."""
    now = datetime.now(timezone.utc)
    y, qtr = now.year, (now.month - 1) // 3
    out = []
    for _ in range(quarters):
        start = datetime(y, qtr * 3 + 1, 1, tzinfo=timezone.utc)
        ey, eq = (y, qtr + 1) if qtr < 3 else (y + 1, 0)
        end = datetime(ey, eq * 3 + 1, 1, tzinfo=timezone.utc)
        try:
            d = ctx.net.get_json(API + "search", params={
                "query": term, "tags": "(story,comment)", "hitsPerPage": 0,
                "numericFilters": f"created_at_i>={int(start.timestamp())},created_at_i<{int(end.timestamp())}"})
            n = int(d.get("nbHits", 0))
        except Exception:  # noqa: BLE001
            n = None
        out.append({"period": f"{y}-Q{qtr + 1}", "start": start.timestamp(), "count": n,
                    "partial": end > now})
        y, qtr = (y, qtr - 1) if qtr > 0 else (y - 1, 3)
    return list(reversed(out))


def fetch(ctx: Ctx) -> list[Doc]:
    seen: set[str] = set()
    docs: list[Doc] = []

    def add(hits):
        for h in hits:
            d = _doc(h)
            if d and d.uid not in seen:
                seen.add(d.uid)
                docs.append(d)

    hits_n = ctx.depth["hn_hits"]
    if ctx.mode == "discover":
        since = int(time.time() - 540 * 86400)
        if ctx.query:
            # sector given: the sector words AND a pain cue (exact phrases + a sector word are too rare)
            cues = ("wish there was", "frustrating", "would pay", "is there a tool", "nightmare", "hate", "problem with",
                    "someone should build", "expensive", "manually", "broken", "alternative")
            local = ctx.market.get("suffix") or ""
            for i, cue in enumerate(cues):
                # HN is global: for a local market, half the queries name the market so local discussions surface
                q = f"{ctx.query} {local} {cue}" if local and i % 2 == 0 else f"{ctx.query} {cue}"
                add(_search(ctx, "search", query=q, tags="comment", hitsPerPage=min(hits_n, 60),
                            numericFilters=f"created_at_i>{int(time.time() - 3 * 365 * 86400)}"))
            if local:
                add(_search(ctx, "search", query=f"{ctx.query} {local}", tags="(story,comment)", hitsPerPage=min(hits_n, 80)))
        else:
            for phrase in PAIN_PHRASES:
                add(_search(ctx, "search", query=f'"{phrase}"', tags="comment", hitsPerPage=hits_n, advancedSyntax="true",
                            numericFilters=f"created_at_i>{since}"))
        add(_search(ctx, "search", query=f"Ask HN {ctx.query}".strip(), tags="ask_hn", hitsPerPage=50,
                    numericFilters=f"created_at_i>{since}"))
        ctx.log(f"hn: {len(docs)} pain-phrase comments & Ask HN threads", "info")
        if ctx.query:
            ctx.entities["hn_trend"] = quarterly_trend(ctx, ctx.query)
        return docs

    queries = ctx.queries()[:3]
    for q in queries:
        add(_search(ctx, "search", query=q, tags="story", hitsPerPage=50))
        add(_search(ctx, "search", query=q, tags="ask_hn", hitsPerPage=30))
        for page in range(ctx.depth["hn_comment_pages"]):
            add(_search(ctx, "search", query=q, tags="comment", hitsPerPage=hits_n, page=page))
    # pain-targeted retrieval: comments that mention the topic AND a pain/ask cue
    for cue in ("alternative", "wish", "pay", "frustrating", "hate", "looking for", "expensive", "built our own"):
        add(_search(ctx, "search", query=f"{ctx.core} {cue}", tags="comment", hitsPerPage=50))
    add(_search(ctx, "search_by_date", query=ctx.core, tags="comment", hitsPerPage=hits_n))
    for q in ctx.short_queries()[:3]:
        if q.lower() not in [x.lower() for x in queries]:
            add(_search(ctx, "search", query=q, tags="comment", hitsPerPage=min(hits_n, 60)))
    ctx.log(f"hn: {len(docs)} stories & comments", "info")
    ctx.entities["hn_trend"] = quarterly_trend(ctx, _trend_term(ctx))
    return docs


def _trend_term(ctx: Ctx) -> str:
    """The most specific phrasing that HN has actually used (all-word AND search returns 0 for long topics)."""
    for term in [ctx.core, *ctx.short_queries()]:
        try:
            n = ctx.net.get_json(API + "search", params={"query": term, "tags": "(story,comment)", "hitsPerPage": 0}).get("nbHits", 0)
        except Exception:  # noqa: BLE001
            n = 0
        if n >= 40:
            return term
    return ctx.short_queries()[-1]
