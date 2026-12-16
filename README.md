# augur

Find out what people actually want built, before you build it.

I kept starting projects from ideas that sounded good to me. So I built a tool that reads what people complain about online, pulls out the problems that keep coming up, scores them, finds who already sells a fix, and turns the evidence into idea cards. It runs on my laptop, and the LLM part is optional.

```
augur scan "invoicing for freelancers"         # deep-dive one market
augur scan "GST for kirana stores" -m in       # same, localised to India
augur discover "defense and govtech" -m in     # open-ended: hunt for "I wish there was…"
augur serve                                    # web UI at http://127.0.0.1:2847
```

## What you get from a scan

- **Opportunity themes.** Complaints and wishes grouped into problems, each scored 0-100. You can see why every score is what it is.
- **Idea cards.** The problem in the customer's own words, who has it, a wedge, an MVP, a price anchor taken from prices people actually mention, rivals and their weak spots, a two-week validation plan, and risks.
- **A competitor map.** Found through app stores, GitHub, funding news, "best X" lists and the brand names people drop. It shows ratings, the real 1-2 star share, and what their worst reviews say.
- **Market signals.** Hacker News mentions per quarter over 4 years, news momentum, funding headlines, and market-size claims from the web (quoted as written, so take them loosely).
- **Every post behind it**, searchable and filterable. You can label posts and train your own classifier on them.
- **Ask.** Questions answered only from the evidence, with citations. This one needs an LLM.
- **Export** to Markdown, a standalone HTML report, or JSON.

## How it works

```
 sources (in parallel)         local NLP                                 output
 ─────────────────────         ─────────────────────────────────         ────────────────────────
 Hacker News (Algolia)  ┐      embed (MiniLM, ONNX, cached)              themes  → opportunity score
 GitHub repos + issues  │      relevance gate (cosine to topic)          ideas   → evidence cards
 Stack Exchange         │      classify: 1 rules (pain/wish/ask/         competitors → weak spots
 Google Play reviews    ├──▶             switch/wtp/praise)         ──▶  market  → trends, funding,
 App Store (apps)       │                2 embedding prototypes                    size claims
 Google News (local)    │                + your trained head                ↓
 Web search → scrape    │                3 Laya (local classifier)       optional LLM: names themes,
 Reddit (official API)  ┘      cluster (HDBSCAN / spherical k-means)     writes ideas + market brief
                               keyphrases (c-TF-IDF)
```

A first pass gives you full results in 30-60 seconds. Then Laya, a small local classifier, rechecks the posts it's unsure about (about a second each on CPU) and the themes get rebuilt.

Every post gets a signal: `pain` (a complaint), `wish` ("someone should build"), `ask` ("is there a tool for"), `switch` ("alternative to X"), `wtp` ("I'd pay for", or a price), `praise` or `info`. It also flags DIY workarounds like spreadsheets, scripts and "I do it by hand", because those are usually the best sign a tool is missing.

A theme's score is 20% volume, 17% pain intensity, 13% engagement, 16% willingness to pay, 14% unmet need, 12% momentum and 8% agreement across sources. App reviews count half for volume, so one noisy source can't take over.

Some details I'm happy with:

- **It spots brand names without a list.** A word that's capitalised mid-sentence in at least 60% of its uses is a name, so "Wave" the app isn't "wave". It works in any market.
- **Everything gets a relevance check** against your topic with embeddings: posts, search results, size claims, funding news, repos and apps. Store search returns loosely related apps, so apps get a stricter bar. Real competitors score above 0.6, look-alikes below 0.4.
- **It's polite.** Per-host pacing, retries, and a 24-hour disk cache, so running a scan again is nearly free.
- **No topic filter.** Any legal market is fair game, defense and govtech included. The LLM prompt is a neutral analyst that doesn't lecture.

## Setup

I built and use it on Windows 11. The core is plain Python 3.10+ and should run anywhere.

```
git clone https://github.com/harshvardhan-khachane/augur
cd augur
python -m venv .venv
.venv\Scripts\pip install -e .          # on Linux/macOS: .venv/bin/pip install -e .
augur doctor                            # tells you what's working and what's missing
```

On Windows, `augur.cmd` runs it from the venv without activating anything.

Everything below is optional. `augur doctor` checks each one.

- **An LLM** names the themes, writes the idea cards and the market brief, and powers Ask. Any OpenAI-compatible server works: Ollama, LM Studio, OpenRouter, or [inkling-engine](https://github.com/harshvardhan-khachane/inkling-engine), which is what I run. Set it with `augur config llm_url http://127.0.0.1:11434/v1`. Reasoning models are handled. LLM jobs run one at a time in a queue shared by the web UI and the terminal, and anything still waiting can be cancelled.
- **Laya** for better classification of the hard posts: `pip install laya`, then `pip install --no-deps "huggingface-hub>=2.4"`. Laya needs hub 2.x, and fastembed works fine with it despite its pin.
- **Firecrawl + SearXNG** for scraping JavaScript pages and private, reliable web search. `augur stack setup` installs Docker in WSL Ubuntu and pulls about 1.5 GB, and after that the stack starts by itself when a scan needs it. It uses about 4.5 GB of RAM, so `augur stack down` frees it. On Linux or macOS, run `stack/docker-compose.yml` yourself and set `firecrawl_url` and `searxng_url`.
- **Reddit** is the biggest source of pain, but it needs your own free API keys. Create a "script" app at reddit.com/prefs/apps, then `augur config reddit_client_id …` and `augur config reddit_client_secret …`.
- **A GitHub token** makes GitHub searches 3x faster. It's picked up from `gh auth token` if you have the GitHub CLI.
- **Brave Search** works instead of SearXNG: `augur config brave_key …` (there's a free tier).
- **Other languages**: `augur config embed_model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`.

Settings and scans live in `data/`, which is never committed. Set `AUGUR_HOME` to keep them somewhere else.

## Commands

```
augur scan TOPIC [-m in|us|uk|eu|sea|id|br|ae|global] [-d quick|standard|deep] [-k synonym]... [--llm/--no-llm]
augur discover [SECTOR] [-m in]
augur ls · show ID [-w themes|ideas|competitors|evidence|market] · refresh ID · reanalyze ID · rm ID
augur enrich ID [-n 5]            # LLM: theme names, idea cards, market brief
augur ask ID "what would people pay for?"
augur export ID -f html|md|json
augur label ID → augur train → augur reanalyze ID   # train your own classifier head
augur watch ID --every 24h        # re-scan and print new demand signals
augur share on|off                # password-protect the UI before putting it on a public link
augur config [key [value]] · doctor · stack setup|up|down|status|logs · serve
```

## Limits

- **Reddit blocks anonymous access**, so without keys you lose your best source. augur never routes around blocks, and it skips bot-check pages instead of trying to get past them.
- **Apple's review feed comes back empty now.** The App Store still gives apps, ratings and prices, and Google Play supplies the reviews.
- **Without SearXNG or Brave**, search falls back to `ddgs`, which public engines throttle after a few scans.
- **B2G and enterprise markets** have little public complaining. Expect few themes there, and lean on the competitors, market panel and LLM brief. A "Palantir for India" scan found Innefu, Palantir, Snowflake and Fabric plus funding news, but only about 50 demand posts.
- **Hacker News is global**, so themes can skew toward US debates even in a local scan.
- The output is only as good as what people wrote. Themes with thin evidence are marked low-confidence.

## Layout

```
augur/
  cli.py  server.py  pipeline.py  analyze.py  ideas.py  report.py  llm.py  llmqueue.py  doctor.py  search.py
  sources/   hackernews  github  stackexchange  appstores  news  web  reddit
  nlp/       signals (rules)  embed  classify (prototypes + head + Laya)  cluster
  web/       index.html  app.js  style.css   (no build step)
stack/       docker-compose.yml (Firecrawl + SearXNG)  setup-wsl.sh
```

## License

MIT
