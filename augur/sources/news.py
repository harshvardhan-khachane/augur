"""Google News RSS, localised to the market: momentum, funding rounds, and who is getting money."""
from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from .base import Ctx, Doc, clean_html, trim

NAME = "news"
FUNDING = re.compile(r"\b(raises|raised|secures|secured|bags|bagged|funding|series [a-f]\b|seed round|pre-seed|"
                     r"valuation|acquires|acquired|acquisition|ipo|unicorn|invests|backed by)\b", re.I)
AMOUNT = re.compile(r"(?:(?:\$|₹|€|£|USD|INR|Rs\.?)\s?[\d,.]+\s?(?:million|mn|m|billion|bn|b|crore|cr|lakh|k)?\b)|"
                    r"(?:[\d,.]+\s?(?:million|billion|crore|lakh)\s?(?:dollars|rupees|usd|inr)?)", re.I)
VERB_SPLIT = re.compile(r"\s+(raises?|raised|secures?|secured|bags?|bagged|gets|lands|closes|nets|acquires?)\s+", re.I)


def _company(title: str) -> str | None:
    m = VERB_SPLIT.split(title, maxsplit=1)
    if len(m) < 2:
        return None
    head = m[0].strip()
    head = re.split(r"[:|—–-]\s", head)[-1].strip()
    words = head.split()
    if not words or len(words) > 5:
        return None
    if not words[0][:1].isupper():
        return None
    return head.strip("'\" ")


def _feed(ctx: Ctx, q: str) -> list[dict]:
    m = ctx.market
    try:
        body = ctx.net.get_text("https://news.google.com/rss/search", params={"q": q, "hl": m["hl"], "gl": m["gl"], "ceid": m["ceid"]})
        root = ET.fromstring(body)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"news: {e}", "warn")
        return []
    out = []
    for it in root.iter("item"):
        src = it.find("source")
        title = (it.findtext("title") or "").strip()
        source_name = src.text if src is not None else ""
        if source_name and title.endswith(" - " + source_name):
            title = title[: -len(source_name) - 3]
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate") or "").timestamp()
        except (TypeError, ValueError):
            ts = None
        out.append({"title": title, "url": it.findtext("link") or "", "ts": ts, "source": source_name,
                    "source_url": src.get("url") if src is not None else "", "desc": clean_html(it.findtext("description"))})
    return out


def fetch(ctx: Ctx) -> list[Doc]:
    m = ctx.market
    suffix = f" {m['suffix']}" if m["suffix"] else ""
    if ctx.mode == "discover":
        base = ctx.query or "startup"
        queries = [f"{base} startup raises{suffix}", f"{base} problems{suffix}", f"{base} market growth{suffix}"]
    else:
        queries = [f"{ctx.query}{suffix}", f"{ctx.core} startup funding{suffix}", f"{ctx.core} market{suffix}"]
        if m["news_sites"]:
            queries.append(f"{ctx.core} (" + " OR ".join(f"site:{s}" for s in m["news_sites"][:5]) + ")")
    items, seen = [], set()
    for q in queries:
        for it in _feed(ctx, q):
            key = it["title"].lower()[:90]
            if key not in seen:
                seen.add(key)
                items.append(it)
    items = items[: ctx.depth["news"]]
    docs, funding = [], []
    for it in items:
        is_funding = bool(FUNDING.search(it["title"]))
        amt = AMOUNT.search(it["title"])
        meta = {"publisher": it["source"], "funding": is_funding, "amount": amt.group(0) if amt else None}
        if is_funding:
            comp = _company(it["title"])
            funding.append({"company": comp, "amount": meta["amount"], "title": it["title"], "url": it["url"],
                            "ts": it["ts"], "publisher": it["source"]})
        docs.append(Doc(uid="news:" + hashlib.sha1(it["title"].encode()).hexdigest()[:16], source=NAME, kind="news", url=it["url"],
                        title=it["title"], text=trim(it["title"], 400), author=it["source"], community=it["source"],
                        created_at=it["ts"], meta=meta))
    ctx.entities["funding"] = funding
    ctx.log(f"news: {len(docs)} articles, {len(funding)} funding/M&A headlines ({m['name']})", "info")
    return docs
