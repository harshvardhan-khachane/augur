"""Hybrid evidence search over a project: semantic (embeddings) + keyword (SQLite FTS5)."""
from __future__ import annotations

import re

from . import store
from .nlp import embed as E


def evidence_search(pid: int, query: str, k: int = 14, demand_only: bool = False) -> list[dict]:
    where = "AND kind NOT IN ('serp')" + (" AND signal IN ('pain','wish','ask','switch','wtp')" if demand_only else "")
    docs = store.q(f"SELECT id, text, source, kind, url, rating, signal, score, community, created_at FROM docs WHERE project_id=? {where}", (pid,))
    if not docs:
        return []
    X = E.embed([d["text"] for d in docs])
    sims = X @ E.embed_query(query)
    words = [w for w in re.findall(r"\w{3,}", query.lower())][:8]
    boost: dict[int, float] = {}
    if words:
        try:
            rows = store.q("SELECT rowid FROM docs_fts WHERE docs_fts MATCH ? LIMIT 200", (" OR ".join(words),))
            for r in rows:
                boost[r["rowid"]] = 0.08
        except Exception:  # noqa: BLE001
            pass
    scored = sorted(range(len(docs)), key=lambda i: -(sims[i] + boost.get(docs[i]["id"], 0)))
    out = []
    for i in scored[:k]:
        d = dict(docs[i])
        d["sim"] = round(float(sims[i]), 3)
        out.append(d)
    return out
