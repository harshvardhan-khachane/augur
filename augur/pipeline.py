"""The scan pipeline: collect → dedupe → embed → relevance → classify (rules+embeddings+head+Laya) → cluster →
score → competitors → market → ideas → (optional) LLM write-ups."""
from __future__ import annotations

import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

import numpy as np

from . import analyze as A
from . import config, ideas as I, llm, llmqueue, store
from .net import net
from .nlp import classify as C
from .nlp import embed as E
from .nlp import signals as S
from .nlp.cluster import cluster
from .scrape import firecrawl_available
from .sources import LABELS as SRC_LABELS
from .sources import REGISTRY, default_sources
from .sources.base import Ctx

CONTEXT_KINDS = {"app", "repo", "news", "serp", "web"}  # describe the market; never counted as demand
TRUSTED_KINDS = {"review", "app"}  # relevant by construction (they're about competitors found by the topic)
Echo = Callable[[str, str, str, dict], None]


class Logger:
    def __init__(self, pid: int, echo: Echo | None):
        self.pid, self.echo = pid, echo

    def __call__(self, msg: str, level: str = "info", stage: str = "collect", data: dict | None = None):
        store.emit(self.pid, stage, msg, level, data)
        if self.echo:
            self.echo(stage, msg, level, data or {})


def scan(pid: int, *, enrich: bool | None = None, echo: Echo | None = None,
         cancel: llmqueue.CancelToken | None = None) -> dict:
    p = store.get_project(pid)
    if not p:
        raise ValueError(f"no project {pid}")
    log = Logger(pid, echo)
    t0 = time.time()
    run_id = store.run("INSERT INTO runs(project_id, started_at, status) VALUES(?,?,?)", (pid, t0, "running"))
    store.set_status(pid, "running")
    try:
        ents = collect(p, run_id, log)
        laya_on = C.laya_enabled() and p["depth"] != "quick"
        summary = analyze_project(pid, ents, log, use_laya=False, final=not laya_on)
        if laya_on:
            store.set_status(pid, "refining", summary)
            summary = analyze_project(pid, ents, log, use_laya=True)
        summary["timings"] = {"total": round(time.time() - t0, 1)}
        store.run("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?", (time.time(), "done", store.J(summary.get("stats")), run_id))
        n_llm = int(config.get("llm_ideas") or 0) if enrich is None else (int(config.get("llm_ideas") or 3) if enrich else 0)
        if n_llm > 0:
            enrich_project(pid, top=n_llm, echo=echo, autostart=enrich is True, cancel=cancel)
        return summary
    except Exception as e:  # noqa: BLE001
        log(f"Scan failed: {e}", "error", "error", {"trace": traceback.format_exc()[-2000:]})
        store.set_status(pid, "error")
        store.run("UPDATE runs SET finished_at=?, status=? WHERE id=?", (time.time(), "error", run_id))
        raise


# --------------------------------------------------------------------------- collect
def collect(p: dict, run_id: int, log: Logger) -> dict:
    m = config.market(p["market"])
    depth = config.DEPTHS.get(p["depth"], config.DEPTHS["standard"])
    sources = [s for s in (p["sources"] or default_sources()) if s in REGISTRY]
    ctx = Ctx(query=p["query"] or "", mode=p["mode"], market=m, depth=depth, net=net(), keywords=p["keywords"] or [],
              log=lambda msg, level="info": log(msg, level, "collect"))
    if "web" in sources and config.get("stack_autostart"):
        from . import stackctl
        if not stackctl.ensure_up(wait=150, log=lambda msg: log(msg, "info", "collect")):
            log("Local stack didn't come up in time; using fallback search/scraper", "warn", "collect")
        firecrawl_available(force=True)
    log(f"Collecting from {len(sources)} sources · market {m['name']} · depth {p['depth']}"
        + (" · scraper: Firecrawl" if firecrawl_available() else " · scraper: built-in"), stage="collect",
        data={"sources": sources})
    docs = []
    with ThreadPoolExecutor(max_workers=len(sources) or 1) as ex:
        futs = {ex.submit(REGISTRY[s], ctx): s for s in sources}
        for f in as_completed(futs):
            s = futs[f]
            try:
                got = f.result()
            except Exception as e:  # noqa: BLE001
                log(f"{SRC_LABELS.get(s, s)} failed: {e}", "error", "source", {"source": s, "count": 0})
                got = []
            docs += got
            log(f"{SRC_LABELS.get(s, s)}: {len(got)} documents", "info", "source", {"source": s, "count": len(got)})
    seen, uniq = set(), []
    for d in docs:
        key = re.sub(r"\W+", "", (d.text or "").lower())[:220]
        if not key or key in seen:
            continue
        seen.add(key)
        uniq.append(d)
    before = store.one("SELECT COUNT(*) n FROM docs WHERE project_id=?", (p["id"],))["n"]
    store.insert_docs(p["id"], run_id, uniq)
    after = store.one("SELECT COUNT(*) n FROM docs WHERE project_id=?", (p["id"],))["n"]
    store.rebuild_fts()
    log(f"Collected {len(uniq)} unique documents ({after - before} new)", "info", "collect",
        {"unique": len(uniq), "new": after - before, "requests": net().requests, "cache_hits": net().cache_hits})
    # merge with previous entities so refreshes keep context from sources that failed this time
    old = (store.get_project(p["id"])["summary"] or {}).get("entities") or {}
    ents = {**old, **{k: v for k, v in ctx.entities.items() if v}}
    return ents


# --------------------------------------------------------------------------- analyze
def analyze_project(pid: int, ents: dict | None = None, log: Logger | None = None, use_laya: bool = True,
                    final: bool = True) -> dict:
    p = store.get_project(pid)
    log = log or Logger(pid, None)
    if ents is None:
        ents = (p["summary"] or {}).get("entities") or {}
    store.set_status(pid, "analyzing")
    t0 = time.time()
    docs = store.project_docs(pid)
    if not docs:
        summary = {"stats": {"docs": 0}, "entities": ents}
        store.set_status(pid, "ready", summary)
        log("No documents collected — try a broader topic or other sources", "warn", "done")
        return summary
    n = len(docs)

    # embeddings
    log(f"Embedding {n} documents locally ({E.model_name()})", stage="embed")
    X = E.embed([d["text"] for d in docs], progress=lambda a, b: log(f"embedded {a}/{b}", stage="embed", data={"done": a, "total": b}) if a % 512 < 128 or a == b else None)

    # relevance to the topic
    if p["mode"] != "discover" and p["query"]:
        qv = E.embed_query(p["query"])
        rel = X @ qv
        if p.get("keywords"):
            for kw in p["keywords"]:
                rel = np.maximum(rel, X @ E.embed_query(kw))
    elif p["query"]:
        # discover with a sector: a looser gate (a sector is broad), so posts must still be about it
        rel = X @ E.embed_query(p["query"])
        rel = np.where(rel >= E.rel_threshold() * 0.75, np.maximum(rel, E.rel_threshold()), rel)
    else:
        rel = np.full(n, 0.7, dtype=np.float32)
    # a review is about its app: it's relevant exactly when the app is (an app found by a long/odd query can be off-topic)
    app_rel = {}
    for i, d in enumerate(docs):
        if d["kind"] == "app":
            app_rel[d["uid"].split(":")[-1]] = float(rel[i])
    app_thr = E.rel_threshold() + 0.12  # store search returns loosely related apps; competitors score far higher (calibrated)
    if p["mode"] != "discover" or p["query"]:
        for i, d in enumerate(docs):
            if d["kind"] == "review":
                ar = app_rel.get(str((d.get("meta") or {}).get("app_id")))
                if ar is not None:
                    rel[i] = max(ar, E.rel_threshold()) if ar >= app_thr else min(ar, E.rel_threshold() - 0.01)
    relevant = rel >= E.rel_threshold()
    off_apps = sum(1 for v in app_rel.values() if v < app_thr)
    if off_apps:
        log(f"{off_apps} of {len(app_rel)} store apps look off-topic; their reviews are excluded", "info", "classify")

    # layer 1 + 2
    log("Classifying signals: rules + embedding prototypes" + (" + your trained head" if C.head() else ""), stage="classify")
    rules = [S.analyze(d["text"], d.get("rating")) for d in docs]
    P = C.classify(X, [r["hits"] for r in rules])
    L = C.LABELS
    for i, d in enumerate(docs):
        if d["kind"] == "review" and d.get("rating") is not None:
            prior = np.zeros(len(L), dtype=np.float32)
            r = d["rating"]
            prior[L.index("pain" if r <= 2 else ("praise" if r >= 4 else "info"))] = 1
            P[i] = 0.65 * P[i] + 0.35 * prior
        if d["kind"] in CONTEXT_KINDS:
            P[i] = 0.3 * P[i]
            P[i, L.index("info")] += 0.7
        if d.get("user_label") in L:  # your label always wins
            P[i] = 0
            P[i, L.index(d["user_label"])] = 1

    # layer 3: Laya on the most valuable / uncertain candidates
    laya_used = 0
    if use_laya and C.laya_enabled():
        cap = int(config.get("laya_max_docs") or 250)
        cap = {"quick": cap // 2, "standard": cap, "deep": cap * 2}.get(p["depth"], cap)
        demand_mass = P[:, [L.index(x) for x in S.DEMAND]].sum(axis=1)
        cand = [i for i, d in enumerate(docs) if relevant[i] and d["kind"] not in CONTEXT_KINDS and not d.get("user_label")]
        cand.sort(key=lambda i: -(min(demand_mass[i], 1 - demand_mass[i] + 0.5) + 0.15 * A._eng(docs[i])))
        cand = cand[:cap]
        cached = {i: store.unJ(docs[i].get("laya")) for i in cand if docs[i].get("laya")}
        todo = [i for i in cand if i not in cached]
        if todo:
            log(f"Laya: refining {len(todo)} uncertain/high-signal docs on CPU (~{max(1, round(len(todo) * 1.4 / 60))} min) — results above are already usable", stage="laya")
            res = C.laya_classify([docs[i]["text"] for i in todo],
                                  progress=lambda a, b: log(f"Laya {a}/{b}", stage="laya", data={"done": a, "total": b}) if a % 40 < 8 or a == b else None)
            if res is None:
                log(f"Laya unavailable: {C.laya_status().get('error')}", "warn", "laya")
            else:
                for i, r in zip(todo, res):
                    cached[i] = r
                store.many("UPDATE docs SET laya=? WHERE id=?", [(store.J(cached[i]), docs[i]["id"]) for i in todo if i in cached])
        for i, r in cached.items():
            if not r:
                continue
            P[i] = C.blend_laya(P[i], r)
            if r.get("intensity") is not None:
                rules[i]["intensity"] = round(0.5 * rules[i]["intensity"] + 0.5 * r["intensity"], 3)
            rules[i]["wtp"] = round(max(rules[i]["wtp"], 0.9 * (r.get("would_pay") or 0) if (r.get("would_pay") or 0) > 0.6 else rules[i]["wtp"]), 3)
            laya_used += 1

    sig_idx = P.argmax(axis=1)
    rows = []
    for i, d in enumerate(docs):
        lab = L[int(sig_idx[i])]
        probs = {L[j]: round(float(P[i, j]), 3) for j in np.argsort(-P[i])[:3]}
        demand = float(P[i, [L.index(x) for x in S.DEMAND]].sum())
        d.update(signal=lab, relevance=float(rel[i]), relevant=bool(relevant[i]), intensity=rules[i]["intensity"],
                 wtp=rules[i]["wtp"], sentiment=rules[i]["sentiment"], flags=rules[i]["flags"])
        rows.append((float(rel[i]), lab, float(P[i, sig_idx[i]]), store.J(probs), demand, rules[i]["intensity"], rules[i]["wtp"],
                     rules[i]["sentiment"], store.J(rules[i]["flags"]), d["id"]))
    store.many("UPDATE docs SET relevance=?, signal=?, signal_conf=?, probs=?, pain=?, intensity=?, wtp=?, sentiment=?, flags=?, theme_id=NULL WHERE id=?", rows)

    # cluster demand into themes
    dem_idx = [i for i, d in enumerate(docs) if d["signal"] in S.DEMAND and relevant[i] and d["kind"] not in CONTEXT_KINDS]
    log(f"{len(dem_idx)} demand signals out of {n} documents → clustering into themes", stage="cluster")
    store.run("DELETE FROM themes WHERE project_id=?", (pid,))
    on_apps = {k for k, v in app_rel.items() if v >= app_thr}
    repo_rel = {d["title"]: float(rel[i]) for i, d in enumerate(docs) if d["kind"] == "repo"}
    facts = ents.get("market_facts") or []
    if facts and p["query"]:
        fs = E.embed([f["claim"] for f in facts]) @ E.embed_query(p["query"])
        facts = [f for f, v in zip(facts, fs) if v >= E.rel_threshold()]
    ents_c = {**ents, "apps": [a for a in ents.get("apps", []) if str(a.get("id")) in on_apps or not app_rel],
              "repos": [r for r in ents.get("repos", []) if repo_rel.get(r.get("full_name"), 1.0) >= E.rel_threshold() + 0.05],
              "market_facts": facts}
    competitors = A.build_competitors(docs, ents_c, p["query"] or "")
    known = [c["name"] for c in competitors[:25]]
    themes = []
    if dem_idx:
        dem_docs = [docs[i] for i in dem_idx]
        Xd = X[dem_idx]
        labels = cluster(Xd)
        themes = A.build_themes(dem_docs, labels, Xd, p["query"], known)
        for t in themes:
            t["id"] = store.run(
                "INSERT INTO themes(project_id,rank,label,keywords,size,score,confidence,breakdown,quotes,competitors,personas,timeline,sources,signals,prices,summary) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, t["rank"], t["label"], store.J(t["keywords"]), t["size"], t["score"], t["confidence"], store.J(t["breakdown"]),
                 store.J(t["quotes"]), store.J(t["competitors"]), store.J(t["personas"]), store.J(t["timeline"]), store.J(t["sources"]),
                 store.J(t["signals"]), store.J(t["prices"]),
                 store.J({k: t[k] for k in ("intensity", "engagement", "wtp", "gap", "workaround", "momentum", "momentum_info", "communities", "diversity")})))
            store.many("UPDATE docs SET theme_id=? WHERE id=?", [(t["id"], did) for did in t["doc_ids"]])
    store.run("DELETE FROM competitors WHERE project_id=?", (pid,))
    for c in competitors:
        store.run("INSERT INTO competitors(project_id,name,kind,url,mentions,neg,pos,sentiment,rating,rating_count,price,meta,complaints,praise) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, c["name"], ",".join(c["kinds"]), c.get("url"), c["mentions"], c.get("neg"), c.get("pos"), c.get("sentiment"),
                   c.get("rating"), c.get("rating_count"), c.get("price"),
                   store.J({**c.get("meta", {}), "stars": c.get("stars"), "funding": c.get("funding"), "reviews": c.get("reviews"),
                            "low_share": c.get("low_share"), "complaint_terms": c.get("complaint_terms"), "presence": c.get("presence")}),
                   store.J(c.get("complaints")), store.J(c.get("praise"))))
    rel_titles = {d["title"] for d in docs if d["kind"] == "news" and d["relevant"]}
    ents_m = {**ents_c, "funding": [f for f in ents.get("funding", []) if f.get("title") in rel_titles]}
    market = A.market_overview(docs, ents_m, competitors)
    trends = A.trends(docs)
    I.save_template_ideas(pid, themes, p, competitors)

    src_counts: dict[str, int] = {}
    for d in docs:
        src_counts[d["source"]] = src_counts.get(d["source"], 0) + 1
    sig_counts: dict[str, int] = {}
    for d in docs:
        if d["relevant"]:
            sig_counts[d["signal"]] = sig_counts.get(d["signal"], 0) + 1
    prev = p["summary"] or {}
    summary = {
        "stats": {"docs": n, "relevant": int(relevant.sum()), "demand": len(dem_idx), "themes": len(themes),
                  "competitors": len(competitors), "sources": src_counts, "signals": sig_counts, "laya_docs": laya_used,
                  "wtp_docs": sum(1 for i in dem_idx if (docs[i].get("wtp") or 0) >= 0.3)},
        "market": market, "trends": trends, "entities": ents,
        "engines": {"scraper": "firecrawl" if firecrawl_available() else "builtin", "laya": laya_used > 0,
                    "embed": E.model_name(), "head": bool(C.head())},
        "brief": prev.get("brief"), "analyzed_at": time.time(), "analyze_secs": round(time.time() - t0, 1),
        "top_theme": themes[0]["label"] if themes else None, "top_score": themes[0]["score"] if themes else None,
    }
    store.set_status(pid, "ready" if final else "refining", summary)
    log(f"{'Done' if final else 'First pass'}: {len(themes)} opportunity themes, {len(competitors)} competitors, {laya_used} Laya-checked docs "
        f"({summary['analyze_secs']}s analysis)", "success" if final else "info", "done" if final else "pass1", {"themes": len(themes)})
    return summary


# --------------------------------------------------------------------------- LLM enrichment
def enrich_project(pid: int, top: int = 3, echo: Echo | None = None, autostart: bool = True, brief: bool = True,
                   cancel: llmqueue.CancelToken | None = None) -> int:
    """Waits its turn in the LLM queue (one LLM task at a time across everyone using this laptop), then writes.
    Cancelling `cancel` while it waits skips the write-up (the evidence-only idea cards stay)."""
    log = Logger(pid, echo)
    p = store.get_project(pid)
    waited = False

    def on_wait(ahead: list[dict]) -> None:
        nonlocal waited
        waited = True
        store.set_status(pid, "waiting")
        log(f"Waiting for the LLM: {llmqueue.describe(ahead)}", "info", "queue", {"ahead": ahead})

    started = False
    try:
        with llmqueue.slot(f'write-up for "{p["query"] or "Discover"}"', kind="enrich", pid=pid, on_wait=on_wait,
                           cancel=cancel):
            started = True
            if waited:
                log("The LLM is free: starting the write-up", "info", "queue", {"ahead": []})
            return _enrich(pid, p, top, log, autostart, brief)
    except (llmqueue.Cancelled, KeyboardInterrupt) as e:
        if started:  # Ctrl+C during the write-up itself: not a queue matter
            raise
        log("LLM write-up cancelled before it started; the idea cards stay evidence-only", "warn", "queue",
            {"ahead": [], "cancelled": True})
        store.set_status(pid, "ready")
        if isinstance(e, KeyboardInterrupt):
            raise
        return 0


def _enrich(pid: int, p: dict, top: int, log: Logger, autostart: bool, brief: bool) -> int:
    st = llm.ensure_up() if autostart else llm.status()
    if not st["ok"]:
        log(f"LLM write-ups skipped: no LLM at {st.get('url') or config.get('llm_url')} ({st.get('reason')}). "
            "Idea cards are evidence-only.", "warn", "llm")
        store.set_status(pid, "ready")
        return 0
    store.set_status(pid, "enriching")
    themes = load_themes(pid)
    comps = load_competitors(pid)
    comps_by = {c["name"].lower(): c for c in comps}
    done = 0
    try:
        t0 = time.time()
        names = I.llm_theme_names(themes)
        for tid, name in names.items():
            store.run("UPDATE themes SET label=? WHERE id=? AND project_id=?", (name, tid, pid))
        for t in themes:
            t["label"] = names.get(t["id"], t["label"])
        if themes:
            summ = store.get_project(pid)["summary"] or {}
            summ["top_theme"] = themes[0]["label"]
            store.run("UPDATE projects SET summary=? WHERE id=?", (store.J(summ), pid))
        log(f"Named {len(names)} themes ({round(time.time() - t0)}s)", "success", "llm")
    except Exception as e:  # noqa: BLE001
        log(f"Theme naming failed: {e}", "warn", "llm")
    log(f"Writing {min(top, len(themes))} idea cards with {st.get('model')} (local LLM)", stage="llm")
    for t in themes[:top]:
        try:
            t0 = time.time()
            data = I.llm_idea(t, p, comps_by)
            row = store.one("SELECT id, data FROM ideas WHERE project_id=? AND theme_id=?", (pid, t["id"]))
            base = store.unJ(row["data"], {}) if row else {}
            merged = {**base, **{k: v for k, v in data.items() if v}, "evidence_title": base.get("title"), "llm_model": st.get("model")}
            if row:
                store.run("UPDATE ideas SET title=?, data=?, llm=1 WHERE id=?", (data.get("title") or base.get("title"), store.J(merged), row["id"]))
            done += 1
            log(f"Idea #{t['rank']} written: {data.get('title')} ({round(time.time() - t0)}s)", "success", "llm", {"theme_id": t["id"]})
        except Exception as e:  # noqa: BLE001
            log(f"LLM idea for theme #{t['rank']} failed: {e}", "warn", "llm")
    if brief and themes:
        try:
            p = store.get_project(pid)
            b = I.llm_brief(p, themes, (p["summary"] or {}).get("market", {}), comps)
            summ = p["summary"] or {}
            summ["brief"] = {**b, "model": st.get("model"), "at": time.time()}
            store.set_status(pid, "ready", summ)
            log("Market brief written", "success", "llm")
        except Exception as e:  # noqa: BLE001
            log(f"Market brief failed: {e}", "warn", "llm")
    store.set_status(pid, "ready")
    return done


# --------------------------------------------------------------------------- loaders (shared by CLI, server, reports)
def load_themes(pid: int) -> list[dict]:
    rows = store.q("SELECT * FROM themes WHERE project_id=? ORDER BY rank", (pid,))
    for r in rows:
        for k in ("keywords", "breakdown", "quotes", "competitors", "personas", "timeline", "sources", "signals", "prices"):
            r[k] = store.unJ(r[k], [] if k in ("keywords", "quotes", "competitors", "personas", "timeline", "prices") else {})
        extra = store.unJ(r.pop("summary"), {})
        r.update(extra)
    return rows


def load_competitors(pid: int) -> list[dict]:
    rows = store.q("SELECT * FROM competitors WHERE project_id=? ORDER BY id", (pid,))
    for r in rows:
        r["meta"] = store.unJ(r["meta"], {})
        r["complaints"] = store.unJ(r["complaints"], [])
        r["praise"] = store.unJ(r["praise"], [])
        r["kinds"] = (r.get("kind") or "").split(",")
        r["complaint_terms"] = r["meta"].get("complaint_terms") or []
        r["funding"] = r["meta"].get("funding") or []
        r["low_share"] = r["meta"].get("low_share")
        r["stars"] = r["meta"].get("stars")
    return rows


def load_ideas(pid: int) -> list[dict]:
    rows = store.q("SELECT * FROM ideas WHERE project_id=? ORDER BY rank", (pid,))
    for r in rows:
        r["data"] = store.unJ(r["data"], {})
    return rows
