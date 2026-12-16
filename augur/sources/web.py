"""Open web: search (DuckDuckGo, Bing fallback) → scrape the best pages → competitor lists, pricing, market size claims."""
from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from .. import config
from ..scrape import scrape
from .base import Ctx, Doc, trim

NAME = "web"
SKIP_DOMAINS = ("reddit.com", "youtube.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "linkedin.com",
                "quora.com", "amazon.", "tiktok.com", "pinterest.", "play.google.com", "apps.apple.com", "wikipedia.org")
MARKET_RE = re.compile(r"[^.\n]*\b(market|industry|sector|spend(?:ing)?|TAM)\b[^.\n]*?"
                       r"((?:\$|₹|€|£|USD|INR|Rs\.?)\s?[\d,.]+\s?(?:trillion|billion|million|bn|mn|crore|lakh crore|cr|b|m)\b|"
                       r"[\d,.]+\s?(?:trillion|billion|million|crore)\s?(?:dollars|rupees|USD|INR)?)[^.\n]*(?:\.|\n|$)", re.I)
CAGR_RE = re.compile(r"CAGR[^.\n]{0,40}?([\d.]+\s?%)|([\d.]+\s?%)\s?CAGR", re.I)
HEADING_RE = re.compile(r"^#{2,4}\s*(?:\d+[.)]\s*)?(.+?)\s*$", re.M)


AD_HOSTS = ("bing.com/aclick", "duckduckgo.com/y.js", "googleadservices", "doubleclick.net", "/aclk?")
_search_cache: dict = {}


def _searxng(ctx: Ctx, q: str, n: int) -> list[dict]:
    base = str(config.get("searxng_url") or "").rstrip("/")
    if not base:
        return []
    data = ctx.net.get_json(base + "/search", params={"q": q, "format": "json", "language": f"en-{ctx.market['gl']}"}, retries=1)
    return [{"url": r.get("url", ""), "title": r.get("title", ""), "snippet": r.get("content", "")} for r in data.get("results", [])[:n]]


def _brave(ctx: Ctx, q: str, n: int) -> list[dict]:
    key = config.get("brave_key")
    if not key:
        return []
    data = ctx.net.get_json("https://api.search.brave.com/res/v1/web/search",
                            params={"q": q, "count": min(20, n), "country": ctx.market["gl"]},
                            headers={"X-Subscription-Token": key, "Accept": "application/json"}, retries=1)
    return [{"url": r.get("url", ""), "title": r.get("title", ""), "snippet": r.get("description", "")}
            for r in (data.get("web") or {}).get("results", [])[:n]]


def _ddgs(ctx: Ctx, q: str, n: int) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []
    region = f"{ctx.market['country']}-en" if ctx.market["country"] != "gb" else "uk-en"
    rows = DDGS(timeout=15).text(q, region=region, max_results=n + 4)
    return [{"url": r.get("href", ""), "title": r.get("title", ""), "snippet": r.get("body", "")} for r in rows]


def search_backend() -> str:
    if config.get("searxng_url"):
        return "searxng"
    if config.get("brave_key"):
        return "brave"
    return "ddgs"


def search(ctx: Ctx, q: str, n: int = 10) -> list[dict]:
    """SearXNG (local) → Brave API → ddgs. Ads and redirect links are dropped."""
    key = (q, n, ctx.market["country"])
    if key in _search_cache:
        return _search_cache[key]
    out: list[dict] = []
    for name, fn in (("searxng", _searxng), ("brave", _brave), ("ddgs", _ddgs)):
        try:
            out = fn(ctx, q, n)
        except Exception as e:  # noqa: BLE001
            ctx.log(f"web: {name} search failed ({type(e).__name__}: {str(e)[:80]})", "warn")
            out = []
        if out:
            break
    out = [r for r in out if r["url"].startswith("http") and not any(a in r["url"] for a in AD_HOSTS)][:n]
    _search_cache[key] = out
    return out


def market_facts(text: str, url: str, title: str) -> list[dict]:
    facts = []
    for m in MARKET_RE.finditer(text or ""):
        sent = " ".join(m.group(0).split())
        if 30 < len(sent) < 400:
            cagr = CAGR_RE.search(sent)
            facts.append({"claim": sent, "value": m.group(2), "cagr": (cagr.group(1) or cagr.group(2)) if cagr else None,
                          "url": url, "source": urlparse(url).netloc.replace("www.", ""), "title": title})
        if len(facts) >= 4:
            break
    return facts


def listicle_names(md: str, title: str) -> list[str]:
    if not re.search(r"\b(best|top|alternatives?|vs\.?|compared|comparison|review)\b", title or "", re.I):
        return []
    names = []
    for h in HEADING_RE.findall(md or ""):
        h = re.split(r"\s[-–—:|]\s|:\s", h)[0].strip(" *_`#")
        h = re.sub(r"\[(.+?)\]\(.*?\)", r"\1", h)
        words = h.split()
        if 1 <= len(words) <= 4 and h[:1].isupper() and not re.search(
                r"\b(best|top|conclusion|faq|pricing|features|pros|cons|summary|introduction|overview|why|how|what|"
                r"verdict|table|contents|final|thoughts|related|comparison|methodology|alternatives?)\b", h, re.I):
            names.append(h)
    return names[:25]


def fetch(ctx: Ctx) -> list[Doc]:
    m = ctx.market
    suffix = f" {m['suffix']}" if m["suffix"] else ""
    if ctx.mode == "discover":
        base = ctx.query or "small business"
        queries = [f"{base} biggest problems{suffix}", f"unsolved problems in {base}{suffix}", f"{base} market size{suffix}"]
    else:
        queries = [f"best {ctx.query}{suffix}", f"{ctx.core} alternatives{suffix}", f"{ctx.core} market size{suffix}",
                   f"{ctx.core} pricing", f"{ctx.core} complaints reviews"]
    n = ctx.depth["web_results"]
    results, seen_dom = [], {}
    for q in queries:
        for r in search(ctx, q, n=n):
            dom = urlparse(r["url"]).netloc.lower()
            if any(s in dom for s in SKIP_DOMAINS) or r["url"].lower().endswith(".pdf"):
                continue
            if seen_dom.get(dom, 0) >= 2:
                continue
            seen_dom[dom] = seen_dom.get(dom, 0) + 1
            r["query"] = q
            results.append(r)
    # relevance gate: drop results whose title+snippet isn't about the topic (protects against junk SERPs)
    if results and ctx.query:
        from ..nlp import embed as E
        qv = E.embed_query(ctx.query)
        sims = E.embed([f"{r['title']}. {r['snippet']}" for r in results]) @ qv
        kept = [r for r, s in zip(results, sims) if s >= E.rel_threshold() * 0.9]
        if len(kept) < len(results):
            ctx.log(f"web: dropped {len(results) - len(kept)} off-topic results", "info")
        results = kept
    ctx.entities["serp"] = results
    budget = int(config.get("scrape_pages") or 8)
    # prioritise: listicles/alternatives (competitors), market-size pages, then the rest
    def prio(r):
        t = (r["title"] + " " + r["query"]).lower()
        return 0 if re.search(r"best|alternative|top \d", t) else (1 if "market" in t else 2)
    ranked = sorted(results, key=prio)
    market_pages = [r for r in ranked if prio(r) == 1][:2]  # always read a couple of market-size pages
    to_scrape = market_pages + [r for r in ranked if r not in market_pages][: max(0, budget - len(market_pages))]
    with ThreadPoolExecutor(4) as ex:
        pages = list(ex.map(lambda r: (r, scrape(r["url"])), to_scrape))

    docs: list[Doc] = []
    facts, names, page_meta = [], [], []
    for r, page in pages:
        if not page or len(page.get("markdown") or "") < 200:
            continue
        md = page["markdown"]
        title = page.get("title") or r["title"]
        facts += market_facts(md, r["url"], title)
        names += listicle_names(md, title)
        page_meta.append({"url": r["url"], "title": title, "engine": page.get("engine"), "chars": len(md)})
        # paragraphs become searchable evidence
        paras = [p.strip() for p in re.split(r"\n\s*\n", md) if 120 <= len(p.strip()) <= 1500 and not p.strip().startswith("|")]
        for i, p in enumerate(paras[:30]):
            docs.append(Doc(uid="web:" + hashlib.sha1((r["url"] + str(i)).encode()).hexdigest()[:16], source=NAME, kind="web",
                            url=r["url"], title=title, text=trim(p, 1500), community=urlparse(r["url"]).netloc.replace("www.", ""),
                            meta={"query": r["query"], "engine": page.get("engine")}))
    for r in results:  # search snippets are cheap evidence too
        if r.get("snippet"):
            docs.append(Doc(uid="serp:" + hashlib.sha1(r["url"].encode()).hexdigest()[:16], source=NAME, kind="serp",
                            url=r["url"], title=r["title"], text=trim(f"{r['title']}. {r['snippet']}", 600),
                            community=urlparse(r["url"]).netloc.replace("www.", ""), meta={"query": r["query"]}))
    ctx.entities["market_facts"] = facts
    ctx.entities["listicle_names"] = names
    ctx.entities["pages"] = page_meta
    engines = {p["engine"] for p in page_meta}
    ctx.log(f"web: {len(results)} results ({search_backend()}), {len(page_meta)} pages scraped via {', '.join(sorted(engines)) or '—'}, "
            f"{len(facts)} market-size claims", "info")
    return docs
