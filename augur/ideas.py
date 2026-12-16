"""Idea cards. Built from evidence first (works offline), then optionally sharpened by a local LLM."""
from __future__ import annotations

import re
import statistics
import time

from . import llm, store
from .sources import LABELS as SRC_LABELS

SIGNAL_WORDS = {"pain": "complain", "wish": "wish for a fix", "ask": "ask for a tool", "switch": "want to switch", "wtp": "talk money"}


def _title_case(s: str) -> str:
    return " ".join(w if w.isupper() else w.capitalize() for w in s.split())


def _money_anchor(prices: list[str]) -> str | None:
    vals = []
    for p in prices:
        m = re.search(r"(\d[\d,]*(?:\.\d+)?)", p)
        if m and re.search(r"mo|month|user|seat", p, re.I):
            try:
                vals.append((float(m.group(1).replace(",", "")), p))
            except ValueError:
                pass
    if not vals:
        return None
    med = statistics.median(v for v, _ in vals)
    near = min(vals, key=lambda x: abs(x[0] - med))
    return near[1]


def template_idea(t: dict, project: dict, comps_by_name: dict) -> dict:
    kw = t.get("keywords") or []
    k1 = kw[0] if kw else "this workflow"
    k2 = kw[1] if len(kw) > 1 else ""
    sig = t.get("signals", {})
    n = t["size"]
    persona = t["personas"][0][0] if t.get("personas") else None
    who = persona or (t["communities"][0][0] if t.get("communities") else "users")
    comp_names = [c for c, _ in t.get("competitors", [])][:4]
    top_comp = comp_names[0] if comp_names else None
    dominant = max(("pain", "wish", "ask", "switch", "wtp"), key=lambda s: sig.get(s, 0))
    market = project.get("market", "global")

    K1 = _title_case(k1)
    n_ask = sig.get("ask", 0) + sig.get("wish", 0)
    if dominant == "switch" and top_comp:
        title = f"{top_comp} alternative built around {k1}"
        wedge = f"Target people actively leaving {top_comp}: they already pay, so the switch is the sale. Win on {k2 or 'price and simplicity'}."
    elif t.get("workaround", 0) >= 0.25:
        title = f"{K1}, minus the spreadsheet"
        wedge = f"{round(t['workaround'] * 100)}% of these posts describe a manual workaround (spreadsheets, scripts, by hand). Productise that exact workflow."
    elif dominant in ("ask", "wish"):
        title = f"{K1}" + (f" for {who}" if persona else "") + f" — {n_ask} people asked"
        wedge = f"{n_ask} people asked or wished for this outright. Rank for the words they use and answer their threads."
    elif dominant == "wtp":
        title = f"Paid {k1}" + (f" for {who}" if persona else "") + " — buyers are already talking price"
        wedge = f"{round(t.get('wtp', 0) * 100)}% of posts discuss paying. Charge from day one; compete on outcome, not features."
    else:
        title = f"Fix “{k1}”" + (f" + “{k2}”" if k2 else "") + f" — {sig.get('pain', 0)} complaints"
        wedge = f"Lead with the sharpest pain ({k1}{', ' + k2 if k2 else ''}) and make it disappear in the first 5 minutes of use."

    weak = []
    for c in comp_names:
        cd = comps_by_name.get(c.lower())
        if cd and (cd.get("complaints") or cd.get("complaint_terms")):
            weak.append({"name": c, "rating": cd.get("rating"), "terms": cd.get("complaint_terms", [])[:4],
                         "complaint": (cd.get("complaints") or [None])[0]})
    anchor = _money_anchor(t.get("prices", []))
    srcs = ", ".join(SRC_LABELS.get(s, s) for s in t.get("sources", {}))
    validation = []
    if t.get("quotes"):
        validation.append(f"Reply to / DM the {min(len(t['quotes']), 8)} people quoted below — they described the problem in their own words.")
    if sig.get("ask", 0):
        validation.append(f"{sig['ask']} people literally asked for a tool: ship a landing page targeting their phrasing (\"{k1}\") and measure signups.")
    if anchor:
        validation.append(f"Pre-sell at ~{anchor} — the price point people in this theme already mention.")
    else:
        validation.append("Pre-sell before building: 10 paid pre-orders or 30 waitlist signups in 2 weeks, else drop it.")
    if weak:
        validation.append(f"Run a comparison page vs {weak[0]['name']} built around its top complaint.")
    risks = []
    if t["confidence"] == "low":
        risks.append(f"Thin evidence: {n} posts. Treat as a hypothesis.")
    if t.get("momentum", 0.5) < 0.4:
        risks.append("Chatter is declining versus prior years.")
    strong_inc = [comps_by_name.get(c.lower()) for c in comp_names if comps_by_name.get(c.lower(), {}).get("rating")]
    strong_inc = [c for c in strong_inc if c and (c.get("rating") or 0) >= 4.5 and (c.get("rating_count") or 0) > 5000]
    if strong_inc:
        risks.append(f"Well-loved incumbent: {strong_inc[0]['name']} (★{strong_inc[0]['rating']:.1f}, {strong_inc[0]['rating_count']:,} ratings).")
    if t.get("wtp", 0) < 0.08:
        risks.append("Little talk of paying: may be a nice-to-have.")

    sig_line = ", ".join(f"{v} {SIGNAL_WORDS[k]}" for k, v in sorted(sig.items(), key=lambda x: -x[1]) if k in SIGNAL_WORDS and v)
    return {
        "title": title,
        "one_liner": f"{n} posts across {srcs}: {sig_line}." + (f" Mostly {who}." if persona else ""),
        "problem": t["quotes"][0]["text"] if t.get("quotes") else "",
        "target": [p for p, _ in t.get("personas", [])][:4] or [c for c, _ in t.get("communities", [])][:3],
        "wedge": wedge,
        "mvp": [f"Nail {k}" for k in kw[:3]],
        "pricing": f"Anchor near {anchor}" if anchor else None,
        "competitors": comp_names,
        "weaknesses": weak[:3],
        "validation": validation[:4],
        "risks": risks,
        "market": market,
    }


IDEA_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "one_liner": {"type": "string"},
        "problem": {"type": "string"},
        "target_customer": {"type": "string"},
        "wedge": {"type": "string"},
        "mvp": {"type": "array", "items": {"type": "string"}},
        "differentiation": {"type": "string"},
        "pricing": {"type": "string"},
        "go_to_market": {"type": "string"},
        "validation": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "verdict": {"type": "string"},
    },
    "required": ["title", "one_liner", "problem", "target_customer", "wedge", "mvp", "pricing", "go_to_market", "validation", "risks", "verdict"],
}


def _evidence_block(t: dict, comps_by_name: dict) -> str:
    lines = [f"Theme keywords: {', '.join(t.get('keywords', [])[:8])}",
             f"Posts: {t['size']} | signals: {t.get('signals')} | sources: {t.get('sources')}",
             f"Scores (0-1): {t.get('breakdown')} | opportunity {t.get('score')}/100 | confidence {t.get('confidence')}"]
    if t.get("personas"):
        lines.append("Self-described users: " + ", ".join(f"{p} ({n})" for p, n in t["personas"][:5]))
    if t.get("prices"):
        lines.append("Prices mentioned: " + ", ".join(t["prices"][:6]))
    lines.append("Quotes:")
    for q in t.get("quotes", [])[:7]:
        lines.append(f'- [{q["source"]}] "{q["text"][:230]}"')
    comps = [c for c, _ in t.get("competitors", [])][:5]
    for c in comps:
        cd = comps_by_name.get(c.lower())
        if not cd:
            continue
        bits = [c]
        if cd.get("rating"):
            bits.append(f"★{cd['rating']:.1f} ({cd.get('rating_count') or 0} ratings)")
        if cd.get("price"):
            bits.append(f"price {cd['price']}")
        if cd.get("complaint_terms"):
            bits.append("complaints: " + ", ".join(cd["complaint_terms"][:4]))
        lines.append("Competitor: " + " | ".join(bits))
    return "\n".join(lines)


def llm_idea(t: dict, project: dict, comps_by_name: dict) -> dict:
    from .config import market as mk

    m = mk(project.get("market"))
    goal = (f"Research topic: {project['query']}" if project.get("mode") != "discover"
            else f"Open-ended discovery{(' in ' + project['query']) if project.get('query') else ''}")
    prompt = (f"{goal}\nTarget market: {m['name']} (currency {m['currency']})\n\n{_evidence_block(t, comps_by_name)}\n\n"
              "Turn this evidence into ONE sharp, buildable startup idea for a solo technical founder. Be concrete: a real wedge, "
              "the first 3-5 MVP features, a price, the first 100 customers' channel, how to validate in 2 weeks, the real risks, "
              "and a one-line verdict (build / maybe / skip, and why). Ground everything in the quotes. Respond as JSON.")
    data = llm.chat_json([{"role": "user", "content": prompt}], IDEA_SCHEMA, max_tokens=2000, temperature=0.5)
    return data


BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "where_the_money_is": {"type": "string"},
        "best_bets": {"type": "array", "items": {"type": "string"}},
        "avoid": {"type": "string"},
        "contrarian": {"type": "string"},
    },
    "required": ["headline", "summary", "where_the_money_is", "best_bets", "avoid", "contrarian"],
}


def llm_brief(project: dict, themes: list[dict], market: dict, competitors: list[dict]) -> dict:
    from .config import market as mk

    m = mk(project.get("market"))
    lines = [f"Topic: {project['query'] or '(open discovery)'} | Market: {m['name']}"]
    for t in themes[:8]:
        lines.append(f"- #{t['rank']} {t['label']} — score {t['score']}, {t['size']} posts, signals {t.get('signals')}, "
                     f"wtp {round(t.get('wtp', 0) * 100)}%, momentum {round(t.get('momentum', 0.5), 2)}; e.g. \"{(t.get('quotes') or [{}])[0].get('text', '')[:160]}\"")
    for c in competitors[:8]:
        lines.append(f"Competitor {c['name']}: mentions {c.get('mentions')}, rating {c.get('rating')}, low-star share {c.get('low_share')}, "
                     f"funding {len(c.get('funding', []))}")
    for f in (market.get("facts") or [])[:4]:
        lines.append(f"Market claim ({f['source']}): {f['claim'][:200]}")
    for f in (market.get("funding") or [])[:5]:
        lines.append(f"Funding news: {f['title'][:140]}")
    prompt = "\n".join(lines) + ("\n\nWrite the market brief a founder reads before deciding what to build here. "
                                 "Headline = the single most important insight. Best bets = 3 concrete plays. Respond as JSON.")
    return llm.chat_json([{"role": "user", "content": prompt}], BRIEF_SCHEMA, max_tokens=1800, temperature=0.4)


def ask(project: dict, question: str, evidence: list[dict]) -> str:
    ctx = "\n".join(f"[{i + 1}] ({d['source']}{', ★' + str(int(d['rating'])) if d.get('rating') else ''}) {d['text'][:400]}"
                    for i, d in enumerate(evidence[:14]))
    prompt = (f"Research topic: {project['query'] or '(open discovery)'}\nEvidence from real users:\n{ctx}\n\n"
              f"Question: {question}\nAnswer concisely, citing evidence numbers like [3]. If the evidence doesn't cover it, say so.")
    return llm.chat([{"role": "user", "content": prompt}], max_tokens=1600, temperature=0.3)


NAMES_SCHEMA = {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "integer"}, "name": {"type": "string"}}, "required": ["id", "name"]}}}, "required": ["names"]}


def llm_theme_names(themes: list[dict]) -> dict[int, str]:
    """One call names every theme in plain words (keyword soup → 'Paywall after the first invoice')."""
    lines = []
    for t in themes[:16]:
        qs = " | ".join(q["text"][:110] for q in t.get("quotes", [])[:3])
        lines.append(f"id={t['id']} keywords={', '.join(t.get('keywords', [])[:6])} quotes: {qs}")
    prompt = ("Name each customer-problem theme in 3-7 plain words, as the problem itself (e.g. 'Paywall after the first invoice', "
              "'Clients pay invoices late'). No marketing words.\n" + "\n".join(lines) + "\nRespond as JSON.")
    data = llm.chat_json([{"role": "user", "content": prompt}], NAMES_SCHEMA, max_tokens=1400, temperature=0.2)
    return {int(x["id"]): x["name"].strip() for x in data.get("names", []) if x.get("name")}


def save_template_ideas(pid: int, themes: list[dict], project: dict, competitors: list[dict], top: int = 10) -> None:
    comps_by_name = {c["name"].lower(): c for c in competitors}
    store.run("DELETE FROM ideas WHERE project_id=?", (pid,))
    now = time.time()
    for t in themes[:top]:
        data = template_idea(t, project, comps_by_name)
        store.run("INSERT INTO ideas(project_id,theme_id,rank,title,score,data,llm,created_at) VALUES(?,?,?,?,?,?,0,?)",
                  (pid, t["id"], t["rank"], data["title"], t["score"], store.J(data), now))
