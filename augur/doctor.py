"""Health checks for every engine Augur can use."""
from __future__ import annotations

import importlib.util

from . import config, llm
from .net import net


def _try(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return e


def run_checks(quick: bool = False) -> list[dict]:
    out = []

    def add(name, status, detail, fix=""):
        out.append({"name": name, "status": status, "detail": detail, "fix": fix})

    # sources
    r = _try(lambda: net().get_json("https://hn.algolia.com/api/v1/search", params={"query": "test", "hitsPerPage": 1}, ttl=0))
    add("Hacker News", "ok" if isinstance(r, dict) else "fail", "Algolia API reachable" if isinstance(r, dict) else str(r))
    from .sources.github import token
    add("GitHub", "ok" if token() else "warn", "authenticated (30 searches/min)" if token() else "anonymous (10 searches/min, slower scans)",
        "" if token() else "augur config github_token <token>  (or log in with `gh auth login`)")
    add("Stack Exchange", "ok" if config.get("stackexchange_key") else "ok",
        "keyed (10k/day)" if config.get("stackexchange_key") else "anonymous (300 requests/day/IP — plenty for ~30 scans)")
    add("Google Play", "ok" if importlib.util.find_spec("google_play_scraper") else "fail", "google-play-scraper installed")
    add("App Store", "ok", "iTunes Search API (apps, ratings, prices); Apple's review feed is empty, so reviews come from Google Play")
    add("News", "ok", "Google News RSS, localised per market")
    from .sources import reddit
    add("Reddit", "ok" if reddit.configured() else "off", "official API configured" if reddit.configured() else "off — Reddit blocks anonymous access",
        "" if reddit.configured() else "create a 'script' app at reddit.com/prefs/apps, then: augur config reddit_client_id … ; augur config reddit_client_secret …")
    from .sources.web import search_backend
    sb = search_backend()
    add("Web search", "ok" if sb in ("searxng", "brave") else "warn",
        {"searxng": f"SearXNG at {config.get('searxng_url')}", "brave": "Brave Search API", "ddgs": "ddgs (best-effort DuckDuckGo/Bing aggregator)"}[sb],
        "" if sb != "ddgs" else "for reliable local search: `augur stack setup` (SearXNG + Firecrawl in WSL), then `augur stack up`")
    # scraping
    from .scrape import firecrawl_available
    fc = firecrawl_available(force=True)
    add("Scraper", "ok", f"Firecrawl at {config.get('firecrawl_url')} (JS rendering)" if fc else "built-in (httpx + trafilatura) — Firecrawl not running",
        "" if fc else "optional: `augur stack setup` runs a local Firecrawl for JS-heavy pages")
    # models
    from .nlp import embed as E
    add("Embeddings", "ok", f"{E.model_name()} (local ONNX)")
    from .nlp.classify import head, laya_status
    ls = laya_status()
    add("Laya", "ok" if ls["enabled"] else ("off" if not ls["installed"] else "off"),
        f"{ls['model']} — local decision model, refines top candidates" if ls["enabled"] else "not installed",
        "" if ls["installed"] else "pip install laya  (CPU torch; ~1.7 GB model on first use)")
    h = head()
    add("Your classifier", "ok" if h else "off", f"trained on {h['n']} labels" if h else "untrained — label docs in the UI (or `augur label`) then train")
    st = llm.status()
    add("LLM", "ok" if st["ok"] else "off", f"{st.get('model')} at {st.get('url')}" if st["ok"] else f"none at {st.get('url')} — idea cards stay evidence-only",
        "" if st["ok"] else ("autostart configured: " + str(config.get("llm_autostart")) if config.get("llm_autostart")
                             else "start any OpenAI-compatible server (inkling, Ollama, LM Studio) and `augur config llm_url …`"))
    return out
