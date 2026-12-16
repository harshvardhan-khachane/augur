"""Reddit through the official OAuth API (app-only). Needs your own free "script" app keys:

  https://www.reddit.com/prefs/apps → create app → type "script"
  augur config reddit_client_id <id>;  augur config reddit_client_secret <secret>

Without keys this source is skipped (Reddit blocks anonymous API access).
"""
from __future__ import annotations

import time

import httpx

from .. import config
from .base import Ctx, Doc, trim

NAME = "reddit"
_token: dict = {"value": None, "exp": 0.0}


def configured() -> bool:
    return bool(config.get("reddit_client_id") and config.get("reddit_client_secret"))


def _auth() -> str | None:
    if _token["value"] and time.time() < _token["exp"] - 60:
        return _token["value"]
    r = httpx.post("https://www.reddit.com/api/v1/access_token",
                   auth=(config.get("reddit_client_id"), config.get("reddit_client_secret")),
                   data={"grant_type": "client_credentials"},
                   headers={"User-Agent": config.get("reddit_user_agent")}, timeout=20)
    if r.status_code != 200:
        return None
    d = r.json()
    _token.update(value=d.get("access_token"), exp=time.time() + float(d.get("expires_in", 3600)))
    return _token["value"]


def _get(ctx: Ctx, path: str, params: dict):
    tok = _auth()
    if not tok:
        raise RuntimeError("reddit auth failed (check client id/secret)")
    return ctx.net.get_json("https://oauth.reddit.com" + path, params={**params, "raw_json": 1},
                            headers={"Authorization": f"bearer {tok}", "User-Agent": config.get("reddit_user_agent")})


def _post_doc(p: dict) -> Doc:
    return Doc(uid=f"rd:{p['name']}", source=NAME, kind="post", url="https://www.reddit.com" + p.get("permalink", ""),
               title=p.get("title", ""), text=trim(f"{p.get('title', '')}\n{p.get('selftext', '')}", 3000),
               author=p.get("author", ""), community="r/" + p.get("subreddit", ""), score=float(p.get("score", 0)),
               comments=int(p.get("num_comments", 0)), created_at=p.get("created_utc"))


def _walk_comments(children, out: list, post: dict, depth=0):
    for c in children or []:
        if c.get("kind") != "t1":
            continue
        d = c["data"]
        body = d.get("body") or ""
        if len(body) >= 40 and body not in ("[deleted]", "[removed]"):
            out.append(Doc(uid=f"rd:{d['name']}", source=NAME, kind="comment",
                           url="https://www.reddit.com" + d.get("permalink", ""), title=post.get("title", ""),
                           text=trim(body, 3000), author=d.get("author", ""), community="r/" + d.get("subreddit", ""),
                           score=float(d.get("score", 0)), created_at=d.get("created_utc")))
        rep = d.get("replies")
        if isinstance(rep, dict) and depth < 2:
            _walk_comments(rep.get("data", {}).get("children"), out, post, depth + 1)


def fetch(ctx: Ctx) -> list[Doc]:
    if not configured():
        ctx.log("reddit: skipped — add your Reddit app keys (augur config reddit_client_id …)", "warn")
        return []
    docs: list[Doc] = []
    seen: set[str] = set()
    posts: list[dict] = []
    n = ctx.depth["reddit_posts"]
    q = ctx.query or "\"i wish there was\" OR \"is there an app\" OR \"someone should build\""
    try:
        searches = [("/search", {"q": q, "sort": "relevance", "t": "all", "limit": min(100, n), "type": "link"}),
                    ("/search", {"q": q, "sort": "top", "t": "year", "limit": min(100, n), "type": "link"})]
        subs = ctx.market.get("subreddits") or []
        if subs:
            searches.append((f"/r/{'+'.join(subs)}/search", {"q": q, "restrict_sr": 1, "sort": "relevance", "t": "all", "limit": 100}))
        if ctx.mode == "discover":
            searches.append(("/r/SomebodyMakeThis+AppIdeas+Startup_Ideas/top", {"t": "year", "limit": 100}))
        for path, params in searches:
            data = _get(ctx, path, params)
            for ch in data.get("data", {}).get("children", []):
                p = ch["data"]
                if p["name"] not in seen:
                    seen.add(p["name"])
                    posts.append(p)
                    docs.append(_post_doc(p))
        for p in sorted(posts, key=lambda x: -x.get("num_comments", 0))[: ctx.depth["reddit_comments_posts"]]:
            data = _get(ctx, f"/comments/{p['id']}", {"limit": 100, "depth": 3, "sort": "top"})
            if isinstance(data, list) and len(data) > 1:
                before = len(docs)
                _walk_comments(data[1].get("data", {}).get("children"), docs, p)
                for d in docs[before:]:
                    seen.add(d.uid)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"reddit: {e}", "warn")
    ctx.log(f"reddit: {len(posts)} posts, {len(docs) - len(posts)} comments", "info")
    return docs
