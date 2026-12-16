"""Turn classified documents into decisions: scored opportunity themes, a competitor map, trends, market facts."""
from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict

import numpy as np

from .nlp import signals as S
from .nlp.cluster import best_sentence, keyphrases

LONG_HISTORY = {"hackernews", "github", "stackexchange", "reddit"}
CUES = re.compile("|".join(p.pattern for lab in ("pain", "wish", "ask", "switch", "wtp") for p, _ in S.RULES[lab]), re.I)
WEIGHTS = {"volume": 0.20, "intensity": 0.17, "engagement": 0.13, "wtp": 0.16, "gap": 0.14, "momentum": 0.12, "diversity": 0.08}


def _eng(d: dict) -> float:
    return math.log1p(max(0.0, float(d.get("score") or 0)) + 2 * float(d.get("comments") or 0))


def _month(ts: float) -> str:
    return time.strftime("%Y-%m", time.gmtime(ts))


def monthly(docs: list[dict], months: int = 36) -> list[dict]:
    now = time.time()
    keys = []
    t = time.gmtime(now)
    y, m = t.tm_year, t.tm_mon
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys.reverse()
    c = Counter(_month(d["created_at"]) for d in docs if d.get("created_at"))
    return [{"month": k, "count": c.get(k, 0)} for k in keys]


def momentum(docs: list[dict]) -> tuple[float, dict]:
    """Recent (≤12 mo) vs prior (12-36 mo) monthly rate, on long-history sources only. 0.5 = flat."""
    now = time.time()
    dated = [d for d in docs if d.get("created_at") and d["source"] in LONG_HISTORY]
    recent = sum(1 for d in dated if now - d["created_at"] <= 365 * 86400)
    prior = sum(1 for d in dated if 365 * 86400 < now - d["created_at"] <= 3 * 365 * 86400)
    if len(dated) < 5:
        return 0.5, {"recent": recent, "prior": prior, "ratio": None}
    ratio = (recent / 12 + 0.05) / (prior / 24 + 0.05)
    return float(1 / (1 + math.exp(-1.3 * math.log(ratio)))), {"recent": recent, "prior": prior, "ratio": round(ratio, 2)}


# --------------------------------------------------------------------------- themes
def build_themes(docs: list[dict], labels: np.ndarray, X: np.ndarray, topic: str, known_names: list[str]) -> list[dict]:
    by: dict[int, list[int]] = defaultdict(list)
    for i, l in enumerate(labels):
        if l >= 0:
            by[int(l)].append(i)
    if not by:
        return []
    kp = keyphrases({c: [docs[i]["text"] for i in idx] for c, idx in by.items()}, topic)
    name_res = [(n, _name_re(n)) for n in known_names]
    raw = []
    for c, idx in by.items():
        members = [docs[i] for i in idx]
        cent = X[idx].mean(axis=0)
        cent = cent / (np.linalg.norm(cent) + 1e-9)
        central = X[idx] @ cent
        sig = Counter(d["signal"] for d in members)
        n = len(members)
        flags = Counter(f for d in members for f in (d.get("flags") or []))
        wtp_share = sum(1 for d in members if (d.get("wtp") or 0) >= 0.3 or "price" in (d.get("flags") or [])) / n
        gap_share = (sig["wish"] + sig["ask"] + sig["switch"]) / n
        mom, mom_info = momentum(members)
        eng = [_eng(d) for d in members]
        srcs = Counter(d["source"] for d in members)
        # quotes: central, intense, engaged; spread across sources
        e_max = max(eng) or 1
        rank = sorted(range(n), key=lambda k: -(0.5 * central[k] + 0.3 * (members[k].get("intensity") or 0) + 0.2 * eng[k] / e_max))
        quotes, used_src, seen_q = [], Counter(), set()
        kws = kp.get(c, [])[:6]
        for k in rank:
            d = members[k]
            if used_src[d["source"]] >= 3 and len(srcs) > 1:
                continue
            qt = best_sentence(d["text"], CUES, keywords=kws)
            qk = re.sub(r"\W+", "", qt.lower())[:80]
            if qk in seen_q:
                continue
            seen_q.add(qk)
            used_src[d["source"]] += 1
            quotes.append({"doc_id": d["id"], "text": qt, "url": d["url"], "source": d["source"],
                           "community": d.get("community"), "score": d.get("score"), "signal": d["signal"],
                           "created_at": d.get("created_at"), "rating": d.get("rating")})
            if len(quotes) >= 8:
                break
        personas = Counter(p for d in members for p in S.personas(d["text"]))
        comps = Counter()
        for d in members:
            for m in S.product_mentions(d["text"]):
                comps[m] += 1
            for name, rx in name_res:
                if rx.search(d["text"]):
                    comps[name] += 1
            if d["kind"] == "review" and d.get("meta", {}).get("app"):
                comps[_short(d["meta"]["app"])] += 1
        prices = Counter(p for d in members for p in S.prices(d["text"]))
        eff = sum(0.5 if d["kind"] == "review" else 1.0 for d in members)
        raw.append({
            "cluster": c, "doc_ids": [d["id"] for d in members], "size": n, "effective": eff, "keywords": kp.get(c, [])[:8],
            "signals": dict(sig), "sources": dict(srcs),
            "communities": Counter(d.get("community") or "" for d in members).most_common(6),
            "intensity": float(np.mean([d.get("intensity") or 0 for d in members])),
            "engagement": float(np.mean(eng)), "wtp": wtp_share, "gap": gap_share,
            "workaround": flags.get("workaround", 0) / n, "momentum": mom, "momentum_info": mom_info,
            "diversity": min(1.0, (len(srcs) - 1) / 2.5) if len(srcs) > 1 else 0.0,
            "quotes": quotes, "personas": personas.most_common(6),
            "competitors": [x for x in comps.most_common(8) if x[1] >= 1],
            "prices": [p for p, _ in prices.most_common(8)], "timeline": monthly(members),
        })
    # normalise relative components and score
    max_n = max(t["effective"] for t in raw)
    max_e = max(t["engagement"] for t in raw) or 1
    for t in raw:
        comp = {
            "volume": math.log1p(t["effective"]) / math.log1p(max_n),
            "intensity": min(1.0, t["intensity"] / 0.6),
            "engagement": t["engagement"] / max_e,
            "wtp": min(1.0, t["wtp"] / 0.35),
            "gap": min(1.0, (t["gap"] + 0.5 * t["workaround"]) / 0.6),
            "momentum": t["momentum"],
            "diversity": t["diversity"],
        }
        t["breakdown"] = {k: round(v, 3) for k, v in comp.items()}
        t["score"] = round(100 * sum(WEIGHTS[k] * v for k, v in comp.items()), 1)
        t["confidence"] = "high" if t["size"] >= 15 and len(t["sources"]) >= 2 else ("medium" if t["size"] >= 6 else "low")
        kw = t["keywords"]
        t["label"] = " · ".join(kw[:3]) if kw else f"Theme {t['cluster'] + 1}"
    raw.sort(key=lambda t: -t["score"])
    for i, t in enumerate(raw):
        t["rank"] = i + 1
    return raw


# --------------------------------------------------------------------------- competitors
def _short(name: str) -> str:
    s = re.split(r"\s[-–—|:]\s|:\s|\s\(|,\s|:(?=[A-Z])", name or "")[0].strip()
    return s[:40]


def _name_re(name: str) -> re.Pattern:
    esc = re.escape(name)
    single_plain = " " not in name and name[:1].isupper() and name[1:].islower() and name.isalpha()
    # single ordinary words ("Wave", "Notion") must appear capitalised; distinctive names match any case
    return re.compile(rf"(?<![\w.]){esc}(?![\w])" if single_plain else rf"(?<![\w.]){esc}(?![\w])", 0 if single_plain else re.I)


def build_competitors(docs: list[dict], ents: dict, topic: str = "") -> list[dict]:
    cands: dict[str, dict] = {}

    def add(name: str, **kw):
        name = _short(name)
        if not name or len(name) < 2 or name in S.NOT_NAMES:
            return
        key = name.lower()
        c = cands.setdefault(key, {"name": name, "kinds": set(), "url": "", "rating": None, "rating_count": None,
                                   "stars": None, "price": None, "funding": [], "meta": {}})
        for k, v in kw.items():
            if k == "kind":
                c["kinds"].add(v)
            elif k == "funding":
                c["funding"].append(v)
            elif v not in (None, "") and not c.get(k):
                c[k] = v
            elif k == "meta":
                c["meta"].update(v)

    for a in ents.get("apps", []):
        add(a["name"], kind=a["store"], url=a.get("website") or a.get("url"), rating=a.get("rating"),
            rating_count=a.get("rating_count"), price=a.get("price"),
            meta={f"{a['store']}_url": a.get("url"), "developer": a.get("developer"), "installs": a.get("installs"),
                  "icon": a.get("icon"), f"{a['store']}_id": a.get("id"), "histogram": a.get("histogram")})
    for r in ents.get("repos", [])[:15]:
        add(r["name"], kind="github", url=r.get("homepage") or r.get("url"), stars=r.get("stars"),
            meta={"repo": r.get("full_name"), "repo_url": r.get("url"), "pushed_at": r.get("pushed_at")})
    for f in ents.get("funding", []):
        if f.get("company"):
            add(f["company"], kind="funded", funding={"amount": f.get("amount"), "title": f["title"], "url": f["url"], "ts": f.get("ts")})
    ln = Counter(ents.get("listicle_names", []))
    for nm, k in ln.items():
        brandish = bool(re.search(r"[a-z][A-Z]|\d|\.(io|ai|app|co)$", nm)) or (" " not in nm and nm[1:].islower())
        if k >= 2 or brandish:
            add(nm, kind="listed")

    text_docs = [d for d in docs if d["kind"] not in ("app", "repo", "serp") and d.get("relevant", True)]
    mention_counts = Counter(m for d in text_docs if d["kind"] != "web" for m in S.product_mentions(d["text"]))
    for nm, cnt in mention_counts.items():
        if cnt >= 2:
            add(nm, kind="mentioned")
    # snippets only: SERP titles are Title Case, which would make every word look like a brand
    serp_texts = ["x " + (d["text"].split(". ", 1)[1] if ". " in d["text"] else "") for d in docs if d["kind"] == "serp" and d.get("relevant", True)]
    for nm, cnt in S.proper_nouns(serp_texts, min_docs=2)[:30]:
        add(nm, kind="listed")
    talk = [d["text"] for d in text_docs if d["kind"] not in ("web", "news")]
    for nm, cnt in S.proper_nouns(talk, min_docs=4)[:40]:
        add(nm, kind="mentioned")

    reviews_by_app: dict[str, list[dict]] = defaultdict(list)
    for d in docs:
        if d["kind"] == "review" and d.get("meta", {}).get("app"):
            reviews_by_app[_short(d["meta"]["app"]).lower()].append(d)

    out = []
    for key, c in cands.items():
        rx = _name_re(c["name"])
        own = {str(c["meta"].get("repo") or "").lower()}
        hits = [d for d in text_docs if d["kind"] != "review" and (d.get("community") or "").lower() not in own and rx.search(d["text"])]
        sents = []
        for d in hits[:200]:
            for s in re.split(r"(?<=[.!?])\s+|\n", d["text"]):
                if rx.search(s):
                    sents.append((s.strip(), d))
                    break
        sent_scores = [S.sentiment(s) for s, _ in sents]
        revs = reviews_by_app.get(key, [])
        low = [r for r in revs if (r.get("rating") or 5) <= 2]
        high = [r for r in revs if (r.get("rating") or 0) >= 4]
        # true 1-2★ share: the store's rating histogram, else the unbiased ("most relevant") sample only —
        # 1★/2★ reviews are over-sampled on purpose for pain mining, so they can't be used for this ratio
        hist = c["meta"].get("histogram")
        unbiased = [r for r in revs if (r.get("meta") or {}).get("sample") != "low"]
        c["mentions"] = len(hits)
        c["reviews"] = len(revs)
        c["sentiment"] = round(float(np.mean(sent_scores)), 3) if sent_scores else None
        c["neg"] = round(sum(1 for x in sent_scores if x < -0.2) / len(sent_scores), 3) if sent_scores else None
        c["pos"] = round(sum(1 for x in sent_scores if x > 0.3) / len(sent_scores), 3) if sent_scores else None
        if hist and sum(hist) > 0:
            c["low_share"] = round((hist[0] + hist[1]) / sum(hist), 3)
        elif len(unbiased) >= 15:
            c["low_share"] = round(sum(1 for r in unbiased if (r.get("rating") or 5) <= 2) / len(unbiased), 3)
        else:
            c["low_share"] = None
        c["complaints"] = [best_sentence(r["text"], CUES, 200) for r in sorted(low, key=lambda r: -(r.get("score") or 0))[:5]]
        neg_sents = [s for (s, _), sc in zip(sents, sent_scores) if sc < -0.2]
        c["complaints"] += [s[:200] for s in neg_sents[:3]]
        c["praise"] = [best_sentence(r["text"], None, 160) for r in sorted(high, key=lambda r: -(r.get("score") or 0))[:3]]
        c["complaint_terms"] = (keyphrases({0: [r["text"] for r in low], 1: [r["text"] for r in high] or ["fine"]}, topic)[0][:6]
                                if len(low) >= 4 else [])
        c["kinds"] = sorted(c["kinds"])
        presence = (math.log1p(c["mentions"]) * 1.5 + math.log1p(c.get("rating_count") or 0) * 0.5
                    + math.log1p(c.get("stars") or 0) * 0.4 + 1.5 * len(c["funding"]) + (1 if "listed" in c["kinds"] else 0))
        c["presence"] = round(presence, 2)
        if c["mentions"] == 0 and not ({"appstore", "playstore", "github", "funded", "listed"} & set(c["kinds"])):
            continue
        out.append(c)
    out.sort(key=lambda c: -c["presence"])
    return out[:40]


# --------------------------------------------------------------------------- market & trends
def market_overview(docs: list[dict], ents: dict, competitors: list[dict]) -> dict:
    facts, seen = [], set()
    for f in ents.get("market_facts", []):
        k = (f["value"] or "").lower().replace(" ", "")
        if k in seen:
            continue
        seen.add(k)
        facts.append(f)
    apps = ents.get("apps", [])
    rated = [a for a in apps if a.get("rating")]
    avg_rating = round(float(np.mean([a["rating"] for a in rated])), 2) if rated else None
    total_ratings = int(sum(a.get("rating_count") or 0 for a in apps))
    funding = sorted(ents.get("funding", []), key=lambda f: -(f.get("ts") or 0))
    news = [d for d in docs if d["source"] == "news"]
    return {
        "facts": facts[:12], "funding": funding[:25], "avg_app_rating": avg_rating, "total_app_ratings": total_ratings,
        "apps": len(apps), "repos": len(ents.get("repos", [])), "github_stars": int(sum(r.get("stars") or 0 for r in ents.get("repos", []))),
        "news_timeline": monthly(news, 24), "hn_trend": ents.get("hn_trend") or [],
        "pages": ents.get("pages", []),
    }


def trends(docs: list[dict]) -> dict:
    demand = [d for d in docs if d.get("signal") in S.DEMAND and d.get("relevant")]
    by_src = defaultdict(list)
    for d in demand:
        by_src[d["source"]].append(d)
    return {"demand": monthly(demand), "by_source": {s: monthly(v) for s, v in by_src.items()}}
