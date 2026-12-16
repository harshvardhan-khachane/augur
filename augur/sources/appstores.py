"""App Store (iTunes Search API + official review RSS) and Google Play (google-play-scraper).

Apps are competitors; their 1-3 star reviews are the cheapest map of what the incumbents get wrong.
"""
from __future__ import annotations

from datetime import datetime

from .base import Ctx, Doc, trim


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# --------------------------------------------------------------------------- Apple
def fetch_appstore(ctx: Ctx) -> list[Doc]:
    if not ctx.query:
        return []
    cc = ctx.market["country"]
    n_apps = ctx.depth["apps"]
    apps = []
    for term in [ctx.query, *ctx.short_queries()][:4]:
        try:
            res = ctx.net.get_json("https://itunes.apple.com/search", params={
                "term": term, "entity": "software", "country": cc, "limit": n_apps * 2})
        except Exception as e:  # noqa: BLE001
            ctx.log(f"appstore: {e}", "warn")
            return []
        apps = [a for a in res.get("results", []) if a.get("trackId")][:n_apps]
        if apps:
            break
    docs: list[Doc] = []
    ents = ctx.entities.setdefault("apps", [])
    pages = max(1, min(10, ctx.depth["reviews_per_app"] // 50))
    for a in apps:
        ents.append({"store": "appstore", "id": str(a["trackId"]), "name": a.get("trackName"),
                     "developer": a.get("sellerName") or a.get("artistName"), "rating": a.get("averageUserRating"),
                     "rating_count": a.get("userRatingCount"), "price": a.get("formattedPrice"),
                     "url": a.get("trackViewUrl"), "website": a.get("sellerUrl") or "", "genre": a.get("primaryGenreName"),
                     "description": trim(a.get("description") or "", 600), "icon": a.get("artworkUrl100"),
                     "released": _ts(a.get("releaseDate")), "updated": _ts(a.get("currentVersionReleaseDate"))})
        docs.append(Doc(uid=f"ios:app:{a['trackId']}", source="appstore", kind="app", url=a.get("trackViewUrl", ""),
                        title=a.get("trackName", ""), text=trim(f"{a.get('trackName')}: {a.get('description', '')}", 800),
                        author=a.get("sellerName", ""), community=a.get("trackName", ""),
                        score=float(a.get("userRatingCount") or 0), rating=a.get("averageUserRating")))
        got = 0
        for p in range(1, pages + 1):
            url = f"https://itunes.apple.com/{cc}/rss/customerreviews/page={p}/id={a['trackId']}/sortby=mostrecent/json"
            try:
                feed = ctx.net.get_json(url).get("feed", {})
            except Exception:  # noqa: BLE001
                break
            entries = feed.get("entry") or []
            if isinstance(entries, dict):
                entries = [entries]
            new = 0
            for e in entries:
                if "im:rating" not in e:
                    continue
                rating = float(e["im:rating"]["label"])
                title = e.get("title", {}).get("label", "")
                content = e.get("content", {}).get("label", "")
                docs.append(Doc(uid=f"ios:rev:{e.get('id', {}).get('label')}", source="appstore", kind="review",
                                url=a.get("trackViewUrl", ""), title=title, text=trim(f"{title}. {content}", 2000),
                                author=e.get("author", {}).get("name", {}).get("label", ""), community=a.get("trackName", ""),
                                score=float(e.get("im:voteSum", {}).get("label") or 0), rating=rating,
                                created_at=_ts(e.get("updated", {}).get("label")), meta={"app": a.get("trackName"), "app_id": str(a["trackId"])}))
                new += 1
            got += new
            if new < 40:
                break
        if got == 0 and a is apps[0]:
            # Apple's review RSS has been returning empty feeds; don't spend requests on the rest
            ctx.log("appstore: review feed empty (Apple RSS) — using app metadata only; Google Play supplies reviews", "info")
            pages = 0
    ctx.log(f"appstore: {len(apps)} apps, {len(docs) - len(apps)} reviews ({ctx.market['name']})", "info")
    return docs


# --------------------------------------------------------------------------- Google Play
def fetch_playstore(ctx: Ctx) -> list[Doc]:
    if not ctx.query:
        return []
    try:
        import google_play_scraper as gps
    except ImportError:
        ctx.log("playstore: google-play-scraper not installed", "warn")
        return []
    cc, n_apps = ctx.market["country"], ctx.depth["apps"]
    try:
        found = gps.search(ctx.query, lang="en", country=cc, n_hits=min(30, n_apps * 2))
    except Exception as e:  # noqa: BLE001
        ctx.log(f"playstore: search failed ({e})", "warn")
        return []
    found = [f for f in found if f.get("appId")][:n_apps]
    docs: list[Doc] = []
    ents = ctx.entities.setdefault("apps", [])
    per = ctx.depth["reviews_per_app"]
    for f in found:
        aid = f["appId"]
        try:
            info = gps.app(aid, lang="en", country=cc)
        except Exception:  # noqa: BLE001
            info = f
        ents.append({"store": "playstore", "id": aid, "name": info.get("title"), "developer": info.get("developer"),
                     "rating": info.get("score"), "rating_count": info.get("ratings"), "installs": info.get("realInstalls") or info.get("installs"),
                     "price": "Free" if info.get("free", True) else f"{info.get('currency', '')} {info.get('price')}",
                     "url": f"https://play.google.com/store/apps/details?id={aid}", "website": info.get("developerWebsite") or "",
                     "genre": info.get("genre"), "description": trim(info.get("description") or "", 600), "icon": info.get("icon"),
                     "histogram": info.get("histogram"), "updated": info.get("updated")})
        docs.append(Doc(uid=f"play:app:{aid}", source="playstore", kind="app", url=f"https://play.google.com/store/apps/details?id={aid}",
                        title=info.get("title", ""), text=trim(f"{info.get('title')}: {info.get('description', '')}", 800),
                        author=info.get("developer", ""), community=info.get("title", ""),
                        score=float(info.get("ratings") or 0), rating=info.get("score")))
        # a third each: 1-star, 2-star, most relevant
        batches = [(gps.Sort.MOST_RELEVANT, 1, per // 3), (gps.Sort.MOST_RELEVANT, 2, per // 3), (gps.Sort.MOST_RELEVANT, None, per // 3)]
        for sort, star, count in batches:
            try:
                revs, _ = gps.reviews(aid, lang="en", country=cc, sort=sort, count=max(20, count), filter_score_with=star)
            except Exception:  # noqa: BLE001
                continue
            for r in revs:
                content = r.get("content") or ""
                if len(content) < 25:
                    continue
                at = r.get("at")
                docs.append(Doc(uid=f"play:rev:{r.get('reviewId')}", source="playstore", kind="review",
                                url=f"https://play.google.com/store/apps/details?id={aid}&reviewId={r.get('reviewId')}",
                                title="", text=trim(content, 2000), author=r.get("userName", ""), community=info.get("title", ""),
                                score=float(r.get("thumbsUpCount") or 0), rating=float(r.get("score") or 0),
                                created_at=at.timestamp() if hasattr(at, "timestamp") else None,
                                meta={"app": info.get("title"), "app_id": aid, "reply": bool(r.get("replyContent")),
                                      "sample": "low" if star else "relevant"}))
    ctx.log(f"playstore: {len(found)} apps, {len(docs) - len(found)} reviews ({ctx.market['name']})", "info")
    return docs
