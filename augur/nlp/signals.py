"""Layer 1 of the classifier: fast, high-precision rules.

Extracts demand signals (pain, wish, ask, switch, willingness-to-pay), DIY workarounds, prices,
self-described personas and product mentions. Topic-agnostic: works for any market.
"""
from __future__ import annotations

import re
from functools import lru_cache

LABELS = ["pain", "wish", "ask", "switch", "wtp", "praise", "info"]
DEMAND = {"pain", "wish", "ask", "switch", "wtp"}


def _c(*pats):
    return [re.compile(p, re.I) for p in pats]


RULES: dict[str, list[tuple[re.Pattern, float]]] = {
    "pain": [(p, 1.0) for p in _c(
        r"\bfrustrat\w*", r"\bannoy\w*", r"\bi (?:really )?(?:hate|loathe|despise)\b", r"\bsucks?\b", r"\bnightmare\b",
        r"\bpain(?:ful| in the| point)\b", r"\bwast(?:e|es|ed|ing) (?:so much |a lot of |hours|my |our |time)",
        r"\btedious\b", r"\bclunky\b", r"\bbuggy\b", r"\bterrible\b", r"\bawful\b", r"\bhorrible\b", r"\bstruggl\w+",
        r"\bheadache\b", r"\bfed up\b", r"\bcan'?t stand\b", r"\bso hard to\b", r"\b(?:too|overly) complicated\b",
        r"\bconfusing\b", r"\bunusable\b", r"\buseless\b", r"\bridiculous\b", r"\bkeeps? crashing\b", r"\bcrash(?:es|ed)\b",
        r"\b(?:does ?n[o']t|doesn't|won'?t|never) work\b", r"\bbroken\b", r"\bworst\b", r"\bscam\b", r"\bgarbage\b",
        r"\bdeal ?breaker\b", r"\bdrives me (?:crazy|nuts)\b", r"\bpain\b", r"\bslow as\b", r"\bnothing works\b",
        r"\bno (?:good|decent) (?:way|tool|option|solution)", r"\bmanually\b.*\bevery\b", r"\bhours? (?:every|each|a) (?:day|week)\b",
    )] + [(p, 0.6) for p in _c(r"\boverpriced\b", r"\btoo expensive\b", r"\brip-?off\b", r"\bpoor (?:support|service)\b",
                               r"\bcustomer (?:support|service) (?:is|was) (?:bad|terrible|awful|non-?existent)")],
    "wish": [(p, 1.0) for p in _c(
        r"\bi wish (?:there (?:was|were)|someone|it|they|i could|we had|i had)", r"\bsomeone (?:should|needs to) (?:build|make|create)",
        r"\bwhy (?:is there no|isn'?t there|doesn'?t (?:anyone|anybody|someone)|has(?:n'?t)? no ?one)",
        r"\bwould (?:love|kill for) (?:a|an|to have|if|something)", r"\bit would be (?:great|nice|awesome|amazing|cool) if\b",
        r"\bif only\b", r"\bi'?d love (?:a|an|to see|if)\b", r"\bthere (?:has|needs) to be a better way\b",
        r"\b(?:shut up and )?take my money\b", r"\bfeature request\b", r"\bplease add\b", r"\bmissing feature\b")],
    "ask": [(p, 1.0) for p in _c(
        r"\bis there (?:a|an|any) (?:good |simple |free |cheap |decent |better )?(?:tool|app|service|way|software|product|platform|"
        r"library|website|site|solution|saas|plugin|extension|system)", r"\b(?:does|do) (?:anyone|anybody|you guys) know (?:a|an|of|any)\b",
        r"\blooking for (?:a|an|some) [^.?!]{0,40}(?:tool|app|software|service|solution|platform|way)\b",
        r"\bany (?:recommendations?|suggestions?)\b", r"\bcan (?:anyone|someone|you) recommend\b",
        r"\bwhat (?:do|does) (?:you|everyone|people|y'?all|you guys) use (?:for|to)\b",
        r"\bhow do (?:you|people|others) (?:manage|handle|deal with|track|organi[sz]e)\b", r"\brecommend(?:ation)?s? for\b")],
    "switch": [(p, 1.0) for p in _c(
        r"\balternatives? (?:to|for)\b", r"\bswitch(?:ed|ing)? (?:away )?from\b", r"\bmov(?:ed|ing) (?:away )?from\b",
        r"\bmigrat(?:e|ed|ing) (?:away )?(?:from|off)\b", r"\breplacement for\b", r"\bcancel+(?:ed|ing)? (?:my |our )?subscription\b",
        r"\bditch(?:ed|ing)?\b", r"\bprice (?:hike|increase)\b",
        r"\braised (?:their |the )?prices?\b", r"\bkilled (?:the|their) free (?:plan|tier)\b")]
    + [(re.compile(r"\b(?:leaving|left|quit|instead of) [A-Z][a-z]+[A-Z]?\w*"), 0.7)],  # case-sensitive: a product name
    "wtp": [(p, 1.0) for p in _c(
        r"\b(?:i'?d|i would|we'?d|we would|happy to|willing to|gladly|definitely) pay\b", r"\btake my money\b",
        r"\bworth (?:paying|every penny|the money)\b", r"\bpay (?:good |real )?money for\b", r"\b(?:we|i) (?:pay|spend|paid) [$₹€£]?\d",
        r"[$₹€£]\s?\d[\d,]*(?:\.\d+)?\s?(?:k\b)?\s?(?:/|per|a)\s?(?:mo|month|year|yr|user|seat)\b", r"\bper (?:user|seat) per month\b",
        r"\bshut up and take\b", r"\b(?:paid|premium|pro) (?:plan|tier|version)\b")],
    "praise": [(p, 1.0) for p in _c(
        r"\bi love (?:it|this|using)\b", r"\bgame ?changer\b", r"\bworks (?:great|perfectly|flawlessly)\b", r"\bhighly recommend\b",
        r"\bbest (?:app|tool|software|thing|purchase)\b", r"\b(?:amazing|excellent|fantastic|brilliant) (?:app|tool|product|service)\b",
        r"\bsaved me (?:so much|hours|a lot)\b", r"\bfive stars\b", r"\b5 stars\b", r"\blife ?saver\b")],
}

WORKAROUND = _c(r"\b(?:spreadsheet|excel|google sheets?|airtable|notion)\b", r"\bmanually\b", r"\bby hand\b", r"\bcopy[- ]?past(?:e|ing)\b",
                r"\b(?:hacked|cobbled|duct[- ]taped|glued) together\b", r"\b(?:wrote|built|made) (?:my|our) own\b", r"\bzapier\b",
                r"\bwhatsapp groups?\b", r"\bpen and paper\b", r"\bpost-?it\b", r"\bpython script\b", r"\bin-?house tool\b")
STRONG = re.compile(r"\b(nightmare|hate|worst|unusable|scam|garbage|disaster|hell|insane|furious|infuriating|awful|horrible|useless)\b", re.I)
PRICE = re.compile(
    r"(?:(?:\$|₹|€|£|USD\s?|INR\s?|Rs\.?\s?)\d[\d,]*(?:\.\d+)?\s?(?:k|K|cr|crore|lakh)?"
    r"(?:\s?(?:/|per|a|an)\s?(?:mo(?:nth)?|yr|year|annum|user|seat|week|day|license|licence|month per user))?)"
    r"|(?:\d[\d,]*\s?(?:dollars|bucks|rupees)\s?(?:a|per|/)\s?(?:month|year|user))", re.I)
ROLE_NOUNS = set("""owner developer engineer designer manager founder cofounder co-founder teacher student doctor nurse lawyer
accountant freelancer consultant parent mom dad mother father marketer writer creator agency recruiter landlord realtor
therapist contractor farmer shopkeeper trader investor analyst researcher admin sysadmin cto ceo pm coach tutor
photographer musician artist streamer youtuber dentist physician pharmacist chef baker driver retailer seller merchant
broker architect electrician plumber mechanic veterinarian vet editor journalist salesperson rep sdr founder entrepreneur
solopreneur bookkeeper ca cpa hr professor scientist dev programmer nomad influencer homeowner tenant manufacturer
distributor wholesaler exporter importer clinician surgeon caregiver volunteer pastor officer""".split())
PERSONA_AS = re.compile(r"\bas an? ((?:[a-z][a-z-]+ ){0,3}[a-z][a-z-]+)(?=[ ,.;:!?)]|$)", re.I)
PERSONA_RUN = re.compile(r"\bi (?:run|own|manage|operate|have) an? ((?:small |tiny |local |growing |family )?(?:[a-z-]+ ){0,2}"
                         r"(?:business|shop|store|agency|startup|company|clinic|restaurant|cafe|practice|firm|studio|team|salon|gym|school))\b", re.I)
PERSONA_IM = re.compile(r"\bi'?m an? ((?:[a-z][a-z-]+ ){0,2}[a-z][a-z-]+)(?=[ ,.;:!?)]|$)", re.I)

# product-mention patterns (capitalised names)
NAME = r"([A-Z][\w.+&'-]*[\w+](?:\s(?:[A-Z][\w.+&'-]*[\w+]|AI|HQ|Pro|360|\d+))?)"
MENTION_PATS = [
    re.compile(r"\b(?:alternatives? to|switched (?:away )?from|moved (?:away )?from|migrated (?:away )?from|replaced|ditched|"
               r"cancel+ed|instead of|compared to|better than|cheaper than|tried|using|used|pay(?:ing)? for|subscribed to|"
               r"switched to|moved to|went with|signed up for|stuck with|stick with|recommend|love|hate)\s+" + NAME),
    re.compile(NAME + r"\s+(?:is|are|was|were|has been|feels)\s+(?:too |so |really |way |pretty |super |very |kinda )?"
               r"(?:expensive|overpriced|terrible|awful|great|amazing|slow|buggy|clunky|bloated|garbage|good|bad|solid|decent|"
               r"perfect|useless|horrible|fine|okay|ok|nice|limited|confusing|unreliable)\b"),
    re.compile(NAME + r"\s+vs\.?\s+" + NAME),
]
NOT_NAMES = set("""I The A An It This That These Those My We You They He She If But And Or So Also Just Then When What Why How Yes No
Not Do Does Is Are Edit Update Thanks Thank Hi Hello Honestly Basically Actually Anyway Well Now Here There Some Any All Most
English India Indian US USA UK EU AI API APIs SaaS App Apps iOS Android Windows Mac Linux PDF CSV IMO TBH OP HN TLDR TL Ok OK
One Two Three First Second Last Next Every Each Our Your Their His Her Its Me Him Them Today Yesterday Tomorrow Monday Tuesday
Wednesday Thursday Friday Saturday Sunday January February March April May June July August September October November
December It's I'm I've I'd Don't Can't Doesn't Isn't Won't Didn't Please Maybe Probably Definitely Sure Great Good Bad Love
Hate New Free Pro Premium Plus Business Enterprise Team Teams Personal Basic Standard Version Update Updates Support Customer
Customers Users User People Company Companies Product Products Tool Tools Software Service Services Platform Feature Features
Excel Google Microsoft Apple Amazon Facebook Meta Best Top Word Words PDFs Template Templates Guide Guides Review Reviews
Pricing Plans Plan Login Sign Free Trial Download Home Blog Read More Learn Contact About Features Overview Alternatives
Alternative Compare Comparison Top Rated Most Popular Easy Simple Online Invoice Invoices Invoicing Software Apps Tools
Statement Problem Problems Summary Description Context Motivation Solution Solutions Proposal Proposed Expected Actual Behavior
Behaviour Steps Reproduce Environment Additional Details Notes Example Examples Use Case Cases Workaround Ultimate Request Requests
Bug Bugs Issue Issues Question Questions Answer Answers Edit Edited Note Important Warning Error Errors Success Status Settings
Dashboard Account Profile Admin Manager Management System Systems Data Report Reports Platform Solution Market Industry Startup
Startups Founder Founders Series Seed Round Funding Government Ministry Department State Central National Public Private
Labs Lab Technologies Technology Tech Solutions Group Holdings Ventures Capital Partners Global International Limited Analytics
Software Services Networks Digital Media News Times Today Express Post Journal Daily Weekly Report
Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec Mon Tue Wed Thu Fri Sat Sun AM PM""".split())
KEEP_GENERIC = {"Excel", "Google Sheets", "Notion", "Airtable", "Zapier", "WhatsApp"}


@lru_cache(maxsize=1)
def _vader():
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
        return SentimentIntensityAnalyzer()
    except ImportError:
        return None


def sentiment(text: str) -> float:
    v = _vader()
    if not v:
        return 0.0
    return float(v.polarity_scores(text[:1200])["compound"])


def rule_hits(text: str) -> dict[str, float]:
    hits = {}
    for label, pats in RULES.items():
        s = sum(w for p, w in pats if p.search(text))
        if s:
            hits[label] = s
    return hits


def prices(text: str) -> list[str]:
    out = []
    for m in PRICE.finditer(text):
        s = m.group(0).strip()
        if re.search(r"\d", s) and len(s) >= 2 and s not in out:
            out.append(s)
    return out[:6]


def personas(text: str) -> list[str]:
    out = []
    for m in PERSONA_AS.finditer(text):
        phrase = m.group(1).lower()
        if phrase.split()[-1].rstrip("s") in ROLE_NOUNS:
            out.append(phrase)
    for m in PERSONA_IM.finditer(text):
        phrase = m.group(1).lower()
        if phrase.split()[-1].rstrip("s") in ROLE_NOUNS:
            out.append(phrase)
    for m in PERSONA_RUN.finditer(text):
        out.append("runs a " + m.group(1).lower())
    return list(dict.fromkeys(out))[:4]


def product_mentions(text: str) -> list[str]:
    out = []
    for pat in MENTION_PATS:
        for m in pat.finditer(text):
            for g in m.groups():
                if not g:
                    continue
                g = g.strip(" .'-")
                first = g.split()[0]
                if g in KEEP_GENERIC or (first not in NOT_NAMES and g not in NOT_NAMES and 2 <= len(g) <= 30):
                    out.append(g)
    return out


def analyze(text: str, rating: float | None = None) -> dict:
    """Everything the rules can tell about one document."""
    hits = rule_hits(text)
    flags = sorted(hits)
    if any(p.search(text) for p in WORKAROUND):
        flags.append("workaround")
    pr = prices(text)
    if pr:
        flags.append("price")
    sent = sentiment(text)
    strong = len(STRONG.findall(text))
    excl = min(text.count("!"), 5)
    caps = len(re.findall(r"\b[A-Z]{4,}\b", text))
    pain_w = hits.get("pain", 0) + 0.5 * hits.get("switch", 0)
    intensity = 0.22 * min(pain_w, 3) + 0.35 * max(0.0, -sent) + 0.08 * min(strong, 3) + 0.03 * excl + 0.02 * min(caps, 4)
    if rating is not None and rating <= 2:
        intensity += 0.25
    wtp = min(1.0, 0.6 * hits.get("wtp", 0) + (0.25 if pr else 0))
    return {"hits": hits, "flags": flags, "intensity": round(min(1.0, intensity), 3), "wtp": round(wtp, 3),
            "sentiment": round(sent, 3), "prices": pr, "personas": personas(text)}


GEO_TECH = set("""America American Europe European Asia Asian Africa African Australia Canada Canadian China Chinese Japan Japanese Germany
German France French Spain Spanish Italy Italian Brazil Mexico Russia Russian Korea Korean Singapore Dubai London Paris Berlin
York California Texas Bangalore Bengaluru Mumbai Delhi Hyderabad Chennai Pune Kolkata Netherlands Dutch Sweden Swedish Poland
Python Java JavaScript TypeScript React Node Docker Kubernetes Linux Rust Ruby Rails Django Flask PHP Laravel Go Golang Swift
Kotlin Postgres PostgreSQL MySQL SQLite Redis Chrome Firefox Safari Edge Gmail Outlook Twitter Reddit Hacker News YouTube Wikipedia
GitHub GitLab ChatGPT OpenAI Claude Gemini LLM LLMs GPT Covid COVID Christmas Black Friday Sunday Ltd Inc LLC Pvt GmbH Corp
Mr Mrs Ms Dr Sir Madam Guys Folks Everyone Anyone Someone Nobody Please Sorry Thanks Cheers Regards""".split())


def proper_nouns(texts: list[str], min_docs: int = 3, min_cap_ratio: float = 0.6) -> list[tuple[str, int]]:
    """Brand/company names by capitalisation behaviour: a word that is capitalised mid-sentence in ≥60% of its
    uses is a name ("FreshBooks", "Wave" the app), not a common word ("wave"). Works for any market, no lexicon."""
    from collections import Counter

    cap_docs: Counter = Counter()
    lower_docs: Counter = Counter()
    word_re = re.compile(r"[A-Za-z][\w.+&'-]*[\w+]|[A-Za-z]")
    for t in texts:
        found, lows = set(), set()
        for sent in re.split(r"(?<=[.!?:])\s+|\n+|\s[-–—|]\s", t):
            words = word_re.findall(sent)
            for i in range(1, len(words)):
                w = re.sub(r"['’]s$", "", words[i]).rstrip(".'’")
                if not w or w.lower().endswith(("-based", "-led", "-backed", "-style", "-like", "-driven", "-powered", "-first",
                                                "-native", "-focused", "-owned", "-run", "-wide", "-level", "-")):
                    continue
                if w[0].isupper():
                    if len(w) < 3 or w.isupper() or w in NOT_NAMES or w in GEO_TECH:
                        continue
                    found.add(w)
                    nxt = words[i + 1].rstrip(".'") if i + 1 < len(words) else ""
                    if nxt and nxt[0].isupper() and nxt not in NOT_NAMES and nxt not in GEO_TECH and not nxt.isupper():
                        found.add(f"{w} {nxt}")
                else:
                    lows.add(w)
        cap_docs.update(found)
        lower_docs.update(lows)
    out = []
    for name, n in cap_docs.items():
        if n < min_docs:
            continue
        if " " not in name:
            lw = name.lower()
            ratio = n / (n + lower_docs.get(lw, 0))
            if ratio < min_cap_ratio:
                continue
        out.append((name, n))
    # prefer "Zoho Invoice" over "Zoho" when the pair carries most of the uses
    names = dict(out)
    for name, n in list(names.items()):
        if " " in name and name in names:
            for part in (name.split()[0], name.split()[-1]):  # "Cambridge Analytica" absorbs "Cambridge" and "Analytica"
                if part in names and n >= 0.6 * names[part]:
                    names.pop(part, None)
            head = name.split()[0]
            if head in names and n < 0.6 * names[head]:
                names.pop(name, None)
    return sorted(names.items(), key=lambda x: -x[1])
