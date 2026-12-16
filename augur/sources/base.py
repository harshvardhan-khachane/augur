from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Callable

from ..net import Net


@dataclass
class Doc:
    uid: str
    source: str
    kind: str  # comment | post | story | issue | repo | question | review | app | news | web
    url: str
    title: str
    text: str
    author: str = ""
    community: str = ""
    score: float = 0
    comments: int = 0
    rating: float | None = None
    created_at: float | None = None
    lang: str = ""
    meta: dict = field(default_factory=dict)


@dataclass
class Ctx:
    query: str  # topic (deep mode) or sector (discover mode; may be empty)
    mode: str  # deep | discover
    market: dict
    depth: dict
    net: Net
    keywords: list[str]
    log: Callable[[str, str], None]  # (message, level)
    entities: dict = field(default_factory=dict)  # shared discoveries: competitors found by one source, used by others

    @property
    def core(self) -> str:
        return core_terms(self.query)

    def short_queries(self, max_words: int = 3) -> list[str]:
        """Progressively shorter variants for APIs that require every word to match (GitHub, Stack Exchange,
        app stores, HN counts). 'Palantir-style data analytics government' → 'data analytics government', 'data analytics'…"""
        words = [w for w in re.findall(r"[\w'+.-]+", self.core) if not re.search(r"-(style|like|based)$", w.lower())]
        out: list[str] = []

        def add(v):
            v = " ".join(v.split())
            if v and v.lower() not in [o.lower() for o in out]:
                out.append(v)

        if len(words) <= max_words:
            add(" ".join(words))
        for kw in self.keywords:
            kw_core = core_terms(kw).split()
            if kw_core:
                add(" ".join(kw_core[:max_words]))
        for n in range(min(max_words, len(words)), 1, -1):
            add(" ".join(words[:n]))
            add(" ".join(words[-n:]))
        if words:
            add(words[0] if len(words) == 1 else " ".join(words[:2]))
        return out or [self.query]

    def queries(self) -> list[str]:
        """Topic query variants, most specific first."""
        out = []
        for v in [self.query, self.core, *self.keywords]:
            v = (v or "").strip()
            if v and v.lower() not in [o.lower() for o in out]:
                out.append(v)
        return out


STOP = set("""a an the for of to in on at by with and or but is are be was were it its this that these those my our your
their i we you they me us them as from into about over under up down out off than then so too very can could should would
will just not no yes do does did done have has had having what which who whom when where why how all any both each few more
most other some such only own same app apps tool tools software platform service services solution solutions best top new
india indian based online""".split())


def core_terms(q: str) -> str:
    words = [w for w in re.findall(r"[\w'+.-]+", q or "") if w.lower() not in STOP]
    return " ".join(words) if words else (q or "")


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def clean_html(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"<(br|/p|p|/div|li)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<pre>.*?</pre>", " [code] ", s, flags=re.S | re.I)
    s = _TAG.sub("", s)
    s = html.unescape(s)
    s = _WS.sub(" ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def trim(s: str, n: int = 4000) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


# Phrases people use when they have a problem worth solving. Used by discover mode and to target pain in deep mode.
PAIN_PHRASES = [
    "i wish there was", "is there a tool", "is there an app", "someone should build", "i would pay for",
    "why is there no", "there has to be a better way", "so frustrating", "looking for an alternative to",
    "we ended up building", "i hate using", "is there any software",
]
