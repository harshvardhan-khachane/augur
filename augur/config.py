"""Settings, market profiles and depth presets.

Settings come from (lowest to highest priority): DEFAULTS, data/config.json, env vars AUGUR_<KEY>.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("AUGUR_HOME", ROOT / "data"))
DB_PATH = DATA / "augur.db"
CACHE_DB = DATA / "cache.db"
MODELS_DIR = DATA / "models"
CONFIG_PATH = DATA / "config.json"

DEFAULTS: dict[str, object] = {
    "port": 2847,  # A-U-G-R on a phone keypad
    "firecrawl_url": "http://127.0.0.1:3002",
    "firecrawl_key": "",
    "llm_url": "http://127.0.0.1:8080/v1",  # any OpenAI-compatible server: inkling, Ollama, LM Studio, OpenRouter
    "llm_model": "",  # empty = ask the server
    "llm_key": "",
    "llm_ideas": 3,  # how many top themes get an LLM-written idea card after a scan (0 = off)
    "llm_timeout": 900,
    "llm_autostart": "",  # command that starts your LLM server if it is down, e.g. C:\\tools\\inkling-engine\\inkling.cmd start
    "embed_model": "sentence-transformers/all-MiniLM-L6-v2",  # fast fp32 on CPU; for Hindi etc: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
    "use_laya": "auto",  # auto (use if installed) | on | off
    "laya_model": "convaiinnovations/laya",
    "laya_max_docs": 100,  # per standard scan (quick ×0.5, deep ×2); ~0.85 s each on CPU
    "github_token": "",  # falls back to GITHUB_TOKEN env, then `gh auth token`
    "reddit_client_id": "",
    "reddit_client_secret": "",
    "reddit_user_agent": "augur-market-research/0.1",
    "stackexchange_key": "",
    "searxng_url": "",  # local SearXNG for web search, e.g. http://127.0.0.1:8888 (needs json format enabled)
    "brave_key": "",
    "share_password": "",  # set = share mode: the web UI asks for this access code; settings/delete locked over HTTP
    "stack_autostart": False,  # start the local Firecrawl + SearXNG (WSL Docker) when a scan or the UI needs it
    "stack_distro": "Ubuntu",  # the WSL distro that runs the local stack
    "cache_ttl_hours": 24,
    "scrape_pages": 8,  # web pages scraped per scan (competitor lists, pricing, market size)
}

SECRET_KEYS = {"firecrawl_key", "llm_key", "github_token", "reddit_client_secret", "stackexchange_key", "brave_key", "share_password"}

_lock = threading.Lock()
_file_cache: dict | None = None


def _load_file() -> dict:
    global _file_cache
    if _file_cache is None:
        try:
            _file_cache = json.loads(CONFIG_PATH.read_text("utf-8"))
        except (OSError, ValueError):
            _file_cache = {}
    return _file_cache


def get(key: str, default=None):
    env = os.environ.get("AUGUR_" + key.upper())
    if env is not None:
        base = DEFAULTS.get(key)
        if isinstance(base, bool):
            return env.lower() in ("1", "true", "yes", "on")
        if isinstance(base, int):
            try:
                return int(env)
            except ValueError:
                return base
        return env
    with _lock:
        f = _load_file()
    if key in f:
        return f[key]
    return DEFAULTS.get(key, default)


def set_value(key: str, value) -> None:
    global _file_cache
    base = DEFAULTS.get(key)
    if isinstance(base, int) and not isinstance(base, bool) and isinstance(value, str):
        value = int(value)
    with _lock:
        f = dict(_load_file())
        if value in (None, ""):
            f.pop(key, None)
        else:
            f[key] = value
        DATA.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(f, indent=2), "utf-8")
        _file_cache = f


def all_settings(mask_secrets: bool = True) -> dict:
    out = {}
    for k in DEFAULTS:
        v = get(k)
        if mask_secrets and k in SECRET_KEYS and v:
            v = "•••" + str(v)[-4:]
        out[k] = v
    return out


# --------------------------------------------------------------------------- markets
# A market profile localises every source: app-store country, news edition, local communities,
# currency, and an optional suffix for web queries.
MARKETS: dict[str, dict] = {
    "global": {"name": "Global", "country": "us", "lang": "en", "gl": "US", "hl": "en-US", "ceid": "US:en",
               "currency": "$", "suffix": "", "subreddits": [], "news_sites": []},
    "us": {"name": "United States", "country": "us", "lang": "en", "gl": "US", "hl": "en-US", "ceid": "US:en",
           "currency": "$", "suffix": "", "subreddits": ["smallbusiness", "Entrepreneur"], "news_sites": ["techcrunch.com"]},
    "in": {"name": "India", "country": "in", "lang": "en", "gl": "IN", "hl": "en-IN", "ceid": "IN:en",
           "currency": "₹", "suffix": "India",
           "subreddits": ["india", "IndianStartups", "developersIndia", "StartUpIndia", "indianbusiness",
                          "IndiaInvestments", "bangalore", "mumbai", "delhi", "IndiaTech"],
           "news_sites": ["inc42.com", "entrackr.com", "yourstory.com", "economictimes.indiatimes.com",
                          "livemint.com", "moneycontrol.com", "the-ken.com"]},
    "uk": {"name": "United Kingdom", "country": "gb", "lang": "en", "gl": "GB", "hl": "en-GB", "ceid": "GB:en",
           "currency": "£", "suffix": "UK", "subreddits": ["unitedkingdom", "UKPersonalFinance", "smallbusinessuk"],
           "news_sites": ["sifted.eu", "uktech.news"]},
    "eu": {"name": "Europe (DE)", "country": "de", "lang": "en", "gl": "DE", "hl": "en-DE", "ceid": "DE:en",
           "currency": "€", "suffix": "Europe", "subreddits": ["europe", "germany", "Finanzen"], "news_sites": ["sifted.eu"]},
    "sea": {"name": "Southeast Asia (SG)", "country": "sg", "lang": "en", "gl": "SG", "hl": "en-SG", "ceid": "SG:en",
            "currency": "$", "suffix": "Southeast Asia", "subreddits": ["singapore", "indonesia", "Philippines", "malaysia"],
            "news_sites": ["techinasia.com", "e27.co", "dealstreetasia.com"]},
    "id": {"name": "Indonesia", "country": "id", "lang": "en", "gl": "ID", "hl": "en-ID", "ceid": "ID:en",
           "currency": "Rp", "suffix": "Indonesia", "subreddits": ["indonesia"], "news_sites": ["techinasia.com", "dailysocial.id"]},
    "br": {"name": "Brazil", "country": "br", "lang": "en", "gl": "BR", "hl": "en-BR", "ceid": "BR:pt-419",
           "currency": "R$", "suffix": "Brazil", "subreddits": ["brasil", "investimentos"], "news_sites": ["labsnews.com"]},
    "ae": {"name": "UAE / Gulf", "country": "ae", "lang": "en", "gl": "AE", "hl": "en-AE", "ceid": "AE:en",
           "currency": "AED", "suffix": "UAE", "subreddits": ["dubai", "UAE", "saudiarabia"], "news_sites": ["wamda.com", "magnitt.com"]},
}


def market(code: str | None) -> dict:
    m = MARKETS.get((code or "global").lower(), MARKETS["global"])
    return {"code": (code or "global").lower() if (code or "global").lower() in MARKETS else "global", **m}


# --------------------------------------------------------------------------- depth presets
# Per-source budgets. "pages" = API pages, "items" = per-query hit counts.
DEPTHS: dict[str, dict] = {
    "quick": {"hn_comment_pages": 1, "hn_hits": 100, "gh_issues": 30, "gh_repos": 15, "se_items": 30, "apps": 4,
              "reviews_per_app": 60, "news": 40, "web_results": 8, "reddit_posts": 50, "reddit_comments_posts": 5},
    "standard": {"hn_comment_pages": 2, "hn_hits": 100, "gh_issues": 60, "gh_repos": 25, "se_items": 60, "apps": 6,
                 "reviews_per_app": 150, "news": 80, "web_results": 12, "reddit_posts": 100, "reddit_comments_posts": 10},
    "deep": {"hn_comment_pages": 5, "hn_hits": 100, "gh_issues": 100, "gh_repos": 40, "se_items": 100, "apps": 10,
             "reviews_per_app": 300, "news": 100, "web_results": 20, "reddit_posts": 250, "reddit_comments_posts": 25},
}

ALL_SOURCES = ["hackernews", "github", "stackexchange", "appstore", "playstore", "news", "web", "reddit"]
