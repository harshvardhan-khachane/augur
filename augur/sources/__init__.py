"""Source registry. Each source is `fetch(ctx) -> list[Doc]` and may also drop facts into ctx.entities."""
from . import appstores, github, hackernews, news, reddit, stackexchange, web

REGISTRY = {
    "hackernews": hackernews.fetch,
    "github": github.fetch,
    "stackexchange": stackexchange.fetch,
    "appstore": appstores.fetch_appstore,
    "playstore": appstores.fetch_playstore,
    "news": news.fetch,
    "web": web.fetch,
    "reddit": reddit.fetch,
}

LABELS = {
    "hackernews": "Hacker News",
    "github": "GitHub",
    "stackexchange": "Stack Exchange",
    "appstore": "App Store",
    "playstore": "Google Play",
    "news": "News",
    "web": "Web",
    "reddit": "Reddit",
}


def default_sources() -> list[str]:
    out = [s for s in REGISTRY if s != "reddit"]
    if reddit.configured():
        out.append("reddit")
    return out
