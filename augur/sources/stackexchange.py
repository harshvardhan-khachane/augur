"""Stack Exchange: people asking for tools (softwarerecs, webapps) and struggling with them (superuser, SO).

High-view questions with no accepted answer are unmet needs.
"""
from __future__ import annotations

import time

from .. import config
from .base import Ctx, Doc, clean_html, trim

API = "https://api.stackexchange.com/2.3"
NAME = "stackexchange"
SITES_DEEP = [("softwarerecs", 1.0), ("webapps", 0.6), ("superuser", 0.6), ("stackoverflow", 0.4)]


def _get(ctx: Ctx, path: str, params: dict) -> list[dict]:
    key = config.get("stackexchange_key")
    if key:
        params = {**params, "key": key}
    try:
        data = ctx.net.get_json(API + path, params=params)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"stackexchange: {e}", "warn")
        return []
    if data.get("backoff"):
        time.sleep(min(int(data["backoff"]), 10))
    return data.get("items", [])


def _doc(site: str, it: dict) -> Doc:
    body = clean_html(it.get("body"))
    title = clean_html(it.get("title"))
    return Doc(uid=f"se:{site}:{it['question_id']}", source=NAME, kind="question", url=it.get("link", ""),
               title=title, text=trim(f"{title}\n{body}", 3000), author=(it.get("owner") or {}).get("display_name", ""),
               community=site, score=float(it.get("score", 0)), comments=int(it.get("answer_count", 0)),
               created_at=it.get("creation_date"),
               meta={"views": it.get("view_count", 0), "answered": it.get("is_answered", False),
                     "accepted": "accepted_answer_id" in it, "tags": it.get("tags", [])})


def fetch(ctx: Ctx) -> list[Doc]:
    docs: list[Doc] = []
    n = ctx.depth["se_items"]
    if ctx.mode == "discover":
        since = int(time.time() - 365 * 86400)
        for site in ("softwarerecs", "webapps"):
            params = {"site": site, "sort": "votes", "order": "desc", "pagesize": min(100, n), "fromdate": since, "filter": "withbody"}
            if ctx.query:
                params["q"] = ctx.query
                items = _get(ctx, "/search/advanced", params)
            else:
                items = _get(ctx, "/questions", params)
            docs += [_doc(site, it) for it in items]
        ctx.log(f"stackexchange: {len(docs)} tool requests", "info")
        return docs

    variants = [ctx.core, *ctx.short_queries()][:3]
    for site, share in SITES_DEEP:
        for q in variants:
            items = _get(ctx, "/search/advanced", {"q": q, "site": site, "sort": "relevance", "order": "desc",
                                                   "pagesize": max(10, min(100, int(n * share))), "filter": "withbody"})
            if items:
                docs += [_doc(site, it) for it in items]
                break
    ctx.log(f"stackexchange: {len(docs)} questions", "info")
    return docs
