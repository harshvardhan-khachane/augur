"""augur — local market research engine. CLI entry point."""
from __future__ import annotations

import json
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

from . import config, store  # noqa: E402

app = typer.Typer(add_completion=False, no_args_is_help=True, rich_markup_mode="rich",
                  help="[bold]augur[/] — find markets worth building for. Local-first market research: "
                       "real user pain from HN, GitHub, app stores, Stack Exchange, news and the web → scored opportunities → ideas.")
con = Console(highlight=False)

STAGE_STYLE = {"collect": "cyan", "source": "cyan", "embed": "magenta", "classify": "magenta", "laya": "yellow",
               "cluster": "blue", "done": "green", "llm": "bright_magenta", "error": "red"}


def _echo(stage: str, msg: str, level: str, data: dict):
    if stage == "laya" and "/" in msg and not msg.endswith(("min)", ")")):
        d = data or {}
        if d.get("done") not in (d.get("total"),) and d.get("done", 0) % 40 >= 8:
            return
    style = {"error": "red", "warn": "yellow", "success": "green"}.get(level, STAGE_STYLE.get(stage, "white"))
    con.print(f"  [{style}]●[/] [dim]{stage:<8}[/] {escape(msg)}")


def _project(ref: str) -> dict:
    p = store.get_project(ref)
    if not p:
        con.print(f"[red]No project '{ref}'.[/] Try [bold]augur ls[/].")
        raise typer.Exit(1)
    return p


def _bar(v: float, width: int = 10) -> str:
    n = int(round(max(0.0, min(1.0, v)) * width))
    return "█" * n + "░" * (width - n)


def _spark(series: list[int]) -> str:
    ticks = "▁▂▃▄▅▆▇█"
    if not series or max(series) == 0:
        return "·" * len(series)
    m = max(series)
    return "".join(ticks[min(7, int(v / m * 7.999))] if v else "·" for v in series)


def _print_themes(pid: int, top: int = 10):
    from .pipeline import load_themes

    th = load_themes(pid)[:top]
    if not th:
        con.print("[yellow]No opportunity themes yet.[/]")
        return
    t = Table(box=box.SIMPLE_HEAD, show_lines=False, pad_edge=False, title="[bold]Opportunity themes[/]", title_justify="left")
    t.add_column("#", style="dim", width=3)
    t.add_column("score", justify="right", style="bold")
    t.add_column("theme", max_width=46)
    t.add_column("posts", justify="right")
    t.add_column("signals", max_width=26)
    t.add_column("pay", justify="right")
    t.add_column("trend", no_wrap=True)
    t.add_column("conf", style="dim")
    for x in th:
        sig = x.get("signals") or {}
        sig_s = " ".join(f"{k}:{v}" for k, v in sorted(sig.items(), key=lambda kv: -kv[1])[:3])
        tl = [m["count"] for m in (x.get("timeline") or [])][-18:]
        col = "green" if x["score"] >= 60 else ("yellow" if x["score"] >= 45 else "white")
        t.add_row(str(x["rank"]), f"[{col}]{x['score']:.0f}[/]", escape(x["label"]), str(x["size"]), sig_s,
                  f"{round((x.get('wtp') or 0) * 100)}%", _spark(tl), x["confidence"])
    con.print(t)


def _print_ideas(pid: int, top: int = 5, full: bool = False):
    from .pipeline import load_ideas, load_themes

    themes = {t["id"]: t for t in load_themes(pid)}
    for i in load_ideas(pid)[:top]:
        d = i["data"]
        t = themes.get(i["theme_id"], {})
        lines = []
        if d.get("one_liner"):
            lines.append(f"[italic]{escape(d['one_liner'])}[/]")
        if d.get("problem"):
            lines.append(f"\n[bold]Problem[/]  “{escape(d['problem'][:300])}”")
        tgt = d.get("target_customer") or ", ".join(d.get("target") or [])
        if tgt:
            lines.append(f"[bold]Who[/]      {escape(str(tgt))}")
        if d.get("wedge"):
            lines.append(f"[bold]Wedge[/]    {escape(d['wedge'])}")
        if d.get("mvp"):
            lines.append("[bold]MVP[/]      " + escape(" · ".join(d["mvp"][:5])))
        if d.get("pricing"):
            lines.append(f"[bold]Pricing[/]  {escape(str(d['pricing']))}")
        if d.get("go_to_market"):
            lines.append(f"[bold]GTM[/]      {escape(d['go_to_market'])}")
        if d.get("competitors"):
            lines.append("[bold]Rivals[/]   " + escape(", ".join(d["competitors"][:5])))
        if full or d.get("validation"):
            for v in (d.get("validation") or [])[:4]:
                lines.append(f"  [green]✓[/] {escape(v)}")
        for r in (d.get("risks") or [])[:3]:
            lines.append(f"  [red]![/] {escape(r)}")
        if d.get("verdict"):
            lines.append(f"\n[bold magenta]Verdict[/]  {escape(d['verdict'])}")
        if full:
            for q in (t.get("quotes") or [])[:5]:
                lines.append(f"  [dim]“{escape(q['text'][:200])}” — {q['source']} {q.get('url') or ''}[/]")
        badge = "[bright_magenta]LLM[/] " if i["llm"] else ""
        con.print(Panel("\n".join(lines), title=f"{badge}[bold]#{i['rank']} {escape(i['title'])}[/]  [dim]score {i['score']:.0f}[/]",
                        title_align="left", border_style="bright_magenta" if i["llm"] else "blue", padding=(0, 1)))


def _print_competitors(pid: int, top: int = 15):
    from .pipeline import load_competitors

    cs = load_competitors(pid)[:top]
    if not cs:
        return
    t = Table(box=box.SIMPLE_HEAD, title="[bold]Competitors[/]", title_justify="left", pad_edge=False)
    t.add_column("name", max_width=30)
    t.add_column("found via", style="dim", max_width=22)
    t.add_column("mentions", justify="right")
    t.add_column("sentiment", justify="right")
    t.add_column("rating", justify="right")
    t.add_column("weak spots", max_width=50)
    for c in cs:
        s = c.get("sentiment")
        s_s = "" if s is None else (f"[green]{s:+.2f}[/]" if s > 0.15 else (f"[red]{s:+.2f}[/]" if s < -0.15 else f"{s:+.2f}"))
        r = f"★{c['rating']:.1f}" + (f" [dim]({c['rating_count']:,})[/]" if c.get("rating_count") else "") if c.get("rating") else ""
        if c.get("stars"):
            r = (r + " " if r else "") + f"[dim]⭐{c['stars']:,}[/]"
        weak = ", ".join(c.get("complaint_terms") or []) or (c["complaints"][0][:60] if c.get("complaints") else "")
        t.add_row(escape(c["name"]), ", ".join(k for k in c["kinds"] if k), str(c["mentions"] or ""), s_s, r, escape(weak))
    con.print(t)


def _print_market(p: dict):
    m = (p.get("summary") or {}).get("market") or {}
    rows = []
    for f in (m.get("facts") or [])[:4]:
        rows.append(f"[bold]{escape(f['value'] or '')}[/] {('CAGR ' + f['cagr']) if f.get('cagr') else ''} [dim]— {escape(f['source'])}[/]")
    for f in (m.get("funding") or [])[:5]:
        rows.append(f"💰 {escape(f['title'][:110])} [dim]({escape(f.get('publisher') or '')})[/]")
    hn = [x["count"] or 0 for x in (m.get("hn_trend") or [])]
    if hn:
        rows.append(f"HN mentions / quarter (4y): {_spark(hn)}  [dim]{hn[0]} → {hn[-2] if len(hn) > 1 else hn[-1]}[/]")
    if m.get("avg_app_rating"):
        rows.append(f"Incumbent apps: ★{m['avg_app_rating']} avg over {m.get('apps')} apps, {m.get('total_app_ratings', 0):,} ratings")
    if rows:
        con.print(Panel("\n".join(rows), title="[bold]Market[/]", title_align="left", border_style="cyan", padding=(0, 1)))


def _print_brief(p: dict):
    b = (p.get("summary") or {}).get("brief")
    if not b:
        return
    lines = [f"[bold]{escape(b.get('headline', ''))}[/]", escape(b.get("summary", "")), "",
             f"[bold]Money[/] {escape(b.get('where_the_money_is', ''))}"]
    for x in b.get("best_bets", [])[:3]:
        lines.append(f"  [green]→[/] {escape(x)}")
    if b.get("avoid"):
        lines.append(f"[bold]Avoid[/] {escape(b['avoid'])}")
    if b.get("contrarian"):
        lines.append(f"[bold]Contrarian[/] {escape(b['contrarian'])}")
    con.print(Panel("\n".join(lines), title="[bold bright_magenta]Market brief[/]", title_align="left", border_style="bright_magenta", padding=(0, 1)))


def _report(pid: int, ideas: int = 3):
    p = store.get_project(pid)
    s = p.get("summary") or {}
    st = s.get("stats") or {}
    con.print()
    con.rule(f"[bold]{escape(p['query'] or 'Discovery')}[/] [dim]· {config.market(p['market'])['name']} · {p['depth']} · #{p['id']} {p['slug']}[/]")
    con.print(f"  [bold]{st.get('docs', 0):,}[/] docs · [bold]{st.get('relevant', 0):,}[/] on-topic · [bold]{st.get('demand', 0):,}[/] demand signals · "
              f"[bold]{st.get('themes', 0)}[/] themes · [bold]{st.get('competitors', 0)}[/] competitors · "
              f"[bold]{st.get('wtp_docs', 0)}[/] willingness-to-pay · [dim]Laya-checked {st.get('laya_docs', 0)}[/]")
    _print_brief(p)
    _print_market(p)
    _print_themes(pid)
    _print_competitors(pid, 12)
    _print_ideas(pid, ideas)
    con.print(f"[dim]  Explore it in the UI: [bold]augur serve[/] → http://127.0.0.1:{config.get('port')}/#/p/{pid}   ·   "
              f"export: [bold]augur export {pid} -f html[/][/]")


# --------------------------------------------------------------------------- commands
@app.command()
def scan(topic: str = typer.Argument(..., help="Market, product or problem space, e.g. 'invoicing for freelancers'"),
         market: str = typer.Option("global", "--market", "-m", help=f"One of: {', '.join(config.MARKETS)}"),
         depth: str = typer.Option("standard", "--depth", "-d", help="quick | standard | deep"),
         sources: Optional[str] = typer.Option(None, "--sources", "-s", help="Comma list (default: all available)"),
         kw: list[str] = typer.Option([], "--kw", "-k", help="Extra keywords/synonyms (repeatable)"),
         llm: Optional[bool] = typer.Option(None, "--llm/--no-llm", help="LLM-written idea cards (default: if server is up)"),
         ideas: int = typer.Option(3, "--ideas", "-n", help="Idea cards to print"),
         open_ui: bool = typer.Option(False, "--open", help="Open the result in the web UI")):
    """Deep-dive a market: collect, classify, cluster, score, map competitors, generate ideas."""
    from .pipeline import scan as run_scan

    srcs = [s.strip() for s in sources.split(",")] if sources else []
    pid = store.create_project(topic, "deep", market.lower(), depth, srcs, kw)
    con.print(f"[bold]augur[/] scanning [bold cyan]{escape(topic)}[/] · {config.market(market)['name']} · {depth}  [dim](project #{pid})[/]")
    t0 = time.time()
    try:
        run_scan(pid, enrich=llm, echo=_echo)
    except Exception as e:  # noqa: BLE001
        con.print(f"[red]Scan failed:[/] {escape(str(e))}")
        raise typer.Exit(1)
    con.print(f"  [dim]finished in {time.time() - t0:.0f}s[/]")
    _report(pid, ideas)
    if open_ui:
        _open(pid)


@app.command()
def discover(sector: str = typer.Argument("", help="Optional sector to focus on, e.g. 'healthcare', 'govtech', 'defense'"),
             market: str = typer.Option("global", "--market", "-m"),
             depth: str = typer.Option("standard", "--depth", "-d"),
             llm: Optional[bool] = typer.Option(None, "--llm/--no-llm"),
             ideas: int = typer.Option(5, "--ideas", "-n")):
    """Open-ended idea mining: hunt 'I wish there was…', 'is there a tool…', 'I'd pay for…' across sources."""
    from .pipeline import scan as run_scan

    pid = store.create_project(sector, "discover", market.lower(), depth, [], [])
    con.print(f"[bold]augur[/] discovering pains{(' in [bold cyan]' + escape(sector) + '[/]') if sector else ''} · "
              f"{config.market(market)['name']}  [dim](project #{pid})[/]")
    run_scan(pid, enrich=llm, echo=_echo)
    _report(pid, ideas)


@app.command("ls")
def ls():
    """List projects."""
    rows = store.list_projects()
    if not rows:
        con.print("No projects yet. Try: [bold]augur scan \"invoicing for freelancers\"[/]")
        return
    t = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for c in ("#", "topic", "mode", "market", "status", "docs", "themes", "top theme", "updated"):
        t.add_column(c, style="dim" if c in ("#", "updated") else None)
    for r in rows:
        s = r.get("summary") or {}
        st = s.get("stats") or {}
        t.add_row(str(r["id"]), escape(r["query"] or "(discover)"), r["mode"], r["market"], r["status"], str(st.get("docs", "")),
                  str(st.get("themes", "")), escape((s.get("top_theme") or "")[:40]) + (f" [dim]{s['top_score']:.0f}[/]" if s.get("top_score") else ""),
                  time.strftime("%m-%d %H:%M", time.localtime(r["updated_at"])))
    con.print(t)


@app.command()
def show(ref: str = typer.Argument(..., help="Project id or slug"),
         what: str = typer.Option("report", "--what", "-w", help="report | themes | ideas | competitors | evidence | market"),
         signal: Optional[str] = typer.Option(None, help="Filter evidence by signal"),
         query: Optional[str] = typer.Option(None, "-q", help="Full-text search in evidence"),
         limit: int = typer.Option(20, "--limit", "-l")):
    """Show a project's report or one part of it."""
    p = _project(ref)
    if what == "report":
        _report(p["id"], 5)
    elif what == "themes":
        _print_themes(p["id"], limit)
    elif what == "ideas":
        _print_ideas(p["id"], limit, full=True)
    elif what == "competitors":
        _print_competitors(p["id"], limit)
    elif what == "market":
        _print_market(p)
        _print_brief(p)
    elif what == "evidence":
        where, params = "", []
        if signal:
            where += " AND d.signal=?"
            params.append(signal)
        if query:
            rows = store.q("SELECT d.* FROM docs_fts f JOIN docs d ON d.id=f.rowid WHERE docs_fts MATCH ? AND d.project_id=? "
                           + where + " ORDER BY rank LIMIT ?", (query, p["id"], *params, limit))
        else:
            rows = store.q("SELECT * FROM docs d WHERE project_id=? AND relevance>=0" + where + " ORDER BY pain DESC, score DESC LIMIT ?",
                           (p["id"], *params, limit))
        for d in rows:
            con.print(f"[bold]{d['signal'] or '?'}[/] [dim]{d['source']}/{d['kind']} · {d.get('community') or ''} · ▲{int(d['score'] or 0)}[/]")
            con.print(f"  {escape(d['text'][:280])}")
            con.print(f"  [dim link={d['url']}]{d['url']}[/]")


@app.command()
def refresh(ref: str, llm: Optional[bool] = typer.Option(None, "--llm/--no-llm")):
    """Re-run a project's scan (new posts are merged; labels are kept)."""
    from .pipeline import scan as run_scan

    p = _project(ref)
    run_scan(p["id"], enrich=llm, echo=_echo)
    _report(p["id"])


@app.command()
def reanalyze(ref: str):
    """Re-run analysis only (after labeling/training or config changes); no fetching."""
    from .pipeline import Logger, analyze_project

    p = _project(ref)
    analyze_project(p["id"], None, Logger(p["id"], _echo))
    _report(p["id"])


@app.command()
def enrich(ref: str, top: int = typer.Option(3, "--top", "-n"), brief: bool = typer.Option(True, "--brief/--no-brief")):
    """Write idea cards + a market brief with your local LLM (inkling/Ollama/LM Studio/any OpenAI-compatible)."""
    from .pipeline import enrich_project

    p = _project(ref)
    n = enrich_project(p["id"], top=top, echo=_echo, autostart=True, brief=brief)
    if n:
        p = store.get_project(p["id"])
        _print_brief(p)
        _print_ideas(p["id"], top)


@app.command()
def ask(ref: str, question: str):
    """Ask a question answered from the project's evidence (needs the LLM)."""
    from . import ideas as I
    from .search import evidence_search

    p = _project(ref)
    ev = evidence_search(p["id"], question, 14)
    if not ev:
        con.print("[yellow]No evidence found.[/]")
        return
    from . import llmqueue

    def on_wait(ahead):
        con.print(f"[dim]waiting for the LLM: {escape(llmqueue.describe(ahead))} (Ctrl+C cancels)[/]")

    with llmqueue.slot(f'question on "{p["query"] or "Discover"}" (CLI)', kind="ask", pid=p["id"], on_wait=on_wait):
        with con.status("thinking with your local LLM…"):
            ans = I.ask(p, question, ev)
    con.print(Panel(escape(ans), title=f"[bold]{escape(question)}[/]", title_align="left", border_style="bright_magenta"))
    for i, d in enumerate(ev[:10]):
        con.print(f"  [dim][{i + 1}] {d['source']} {d['url']}[/]")


@app.command()
def export(ref: str, fmt: str = typer.Option("md", "--format", "-f", help="md | html | json"),
           out: Optional[Path] = typer.Option(None, "--out", "-o")):
    """Export a report (Markdown, standalone HTML, or JSON)."""
    from .report import render

    p = _project(ref)
    text = render(p["id"], fmt)
    path = out or Path(f"augur-{p['slug']}.{fmt}")
    path.write_text(text, "utf-8")
    con.print(f"[green]✓[/] wrote {path.resolve()}")


@app.command()
def label(ref: str, n: int = typer.Option(25, "-n", help="How many docs to label")):
    """Teach the classifier: label docs it's least sure about (active learning). Then run `augur train`."""
    from .nlp.signals import LABELS

    p = _project(ref)
    rows = store.q("SELECT id, uid, text, signal, signal_conf, source FROM docs WHERE project_id=? AND user_label IS NULL "
                   "AND relevance>=0.3 AND kind NOT IN ('app','repo','news','serp','web') ORDER BY signal_conf ASC LIMIT ?", (p["id"], n))
    keys = {str(i + 1): l for i, l in enumerate(LABELS)}
    con.print("Labels: " + "  ".join(f"[bold]{k}[/]={v}" for k, v in keys.items()) + "  [bold]s[/]=skip  [bold]q[/]=quit")
    done = 0
    for r in rows:
        con.print(Panel(escape(r["text"][:700]), title=f"{r['source']} · model says [bold]{r['signal']}[/] ({(r['signal_conf'] or 0):.2f})", title_align="left"))
        k = typer.prompt("label", default="s")
        if k == "q":
            break
        if k in keys:
            _save_label(r["id"], keys[k])
            done += 1
    con.print(f"[green]✓[/] {done} labels saved. Run [bold]augur train[/] then [bold]augur reanalyze {p['id']}[/].")


def _save_label(doc_id: int, lab: str):
    d = store.one("SELECT uid, text FROM docs WHERE id=?", (doc_id,))
    store.run("UPDATE docs SET user_label=? WHERE id=?", (lab, doc_id))
    store.run("INSERT INTO labels(doc_uid,text,label,created_at) VALUES(?,?,?,?) ON CONFLICT(doc_uid) DO UPDATE SET label=excluded.label",
              (d["uid"], d["text"], lab, time.time()))


@app.command()
def train():
    """Train your personal classifier head from all labels (used by every future scan)."""
    from .nlp.classify import train_head

    r = train_head()
    if r.get("ok"):
        acc = f", cross-val accuracy {r['cv_accuracy']:.0%}" if r.get("cv_accuracy") else ""
        con.print(f"[green]✓[/] trained on {r['n']} labels ({', '.join(r['classes'])}){acc}")
    else:
        con.print(f"[yellow]{r.get('reason')}[/]")


@app.command()
def watch(ref: str, every: str = typer.Option("24h", help="Interval like 6h, 1d, 30m")):
    """Re-scan a project on an interval and report new demand signals."""
    from .pipeline import scan as run_scan

    p = _project(ref)
    unit = {"m": 60, "h": 3600, "d": 86400}[every[-1]]
    secs = int(float(every[:-1]) * unit)
    con.print(f"Watching #{p['id']} every {every}. Ctrl+C to stop.")
    while True:
        before = {r["uid"] for r in store.q("SELECT uid FROM docs WHERE project_id=?", (p["id"],))}
        run_scan(p["id"], enrich=False, echo=None)
        new = store.q("SELECT * FROM docs WHERE project_id=? AND signal IN ('pain','wish','ask','switch','wtp') AND relevance>=0.33", (p["id"],))
        new = [d for d in new if d["uid"] not in before]
        con.print(f"[bold]{time.strftime('%Y-%m-%d %H:%M')}[/] {len(new)} new demand signals")
        for d in sorted(new, key=lambda d: -(d["score"] or 0))[:8]:
            con.print(f"  [bold]{d['signal']}[/] {escape(d['text'][:160])} [dim]{d['url']}[/]")
        time.sleep(secs)


@app.command()
def rm(ref: str, yes: bool = typer.Option(False, "--yes", "-y")):
    """Delete a project."""
    p = _project(ref)
    if not yes and not typer.confirm(f"Delete #{p['id']} {p['query']}?"):
        raise typer.Exit()
    store.delete_project(p["id"])
    con.print("[green]deleted[/]")


@app.command("config")
def config_cmd(key: Optional[str] = typer.Argument(None), value: Optional[str] = typer.Argument(None)):
    """Show or set settings. `augur config llm_url http://127.0.0.1:11434/v1`"""
    if key is None:
        t = Table(box=box.SIMPLE_HEAD, pad_edge=False)
        t.add_column("key")
        t.add_column("value")
        for k, v in config.all_settings().items():
            t.add_row(k, escape(str(v)))
        con.print(t)
        con.print(f"[dim]file: {config.CONFIG_PATH}  ·  env overrides: AUGUR_<KEY>[/]")
        return
    if key not in config.DEFAULTS:
        con.print(f"[red]unknown key[/] {key}")
        raise typer.Exit(1)
    if value is None:
        con.print(str(config.all_settings().get(key)))
        return
    config.set_value(key, value)
    con.print(f"[green]✓[/] {key} = {value if key not in config.SECRET_KEYS else '•••'}")


@app.command()
def doctor():
    """Check every engine: sources, scraper, search, embeddings, Laya, LLM."""
    from .doctor import run_checks

    for c in run_checks():
        icon = {"ok": "[green]✓[/]", "warn": "[yellow]![/]", "off": "[dim]○[/]", "fail": "[red]✗[/]"}[c["status"]]
        con.print(f" {icon} [bold]{c['name']:<16}[/] {escape(c['detail'])}")
        if c.get("fix"):
            con.print(f"   [dim]{escape(c['fix'])}[/]")


@app.command()
def stack(action: str = typer.Argument("status", help="setup | up | down | status | logs"),
          distro: str = typer.Option("Ubuntu", help="WSL distro")):
    """Local Firecrawl + SearXNG in WSL Docker (setup once, then up/down)."""
    import subprocess

    from . import scrape

    here = Path(__file__).resolve().parent.parent / "stack"
    wsl_path = "/mnt/" + str(here).replace(":", "").replace("\\", "/")
    wsl_path = wsl_path[:5] + wsl_path[5].lower() + wsl_path[6:]
    if action == "setup":
        con.print("Installing Docker Engine in WSL (if needed) and starting Firecrawl + SearXNG — first run pulls ~1.5 GB…")
        r = subprocess.run(["wsl", "-d", distro, "-u", "root", "--", "bash", f"{wsl_path}/setup-wsl.sh"])
        if r.returncode == 0:
            config.set_value("searxng_url", "http://127.0.0.1:8888")
            config.set_value("firecrawl_url", "http://127.0.0.1:3002")
            config.set_value("stack_autostart", True)
            con.print("[green]✓[/] stack ready · augur now uses SearXNG for search and Firecrawl for scraping")
        return
    from . import stackctl

    if action == "up":
        config.set_value("stack_autostart", True)
        with con.status("starting Firecrawl + SearXNG in WSL…"):
            ok = stackctl.ensure_up(wait=180)
        con.print(f"SearXNG: {'[green]up[/]' if ok else '[red]not responding[/]'}  ·  Firecrawl: "
                  f"{'[green]up[/]' if stackctl.firecrawl_up() else '[yellow]starting (takes ~1 min after SearXNG)[/]'}")
    elif action == "down":
        with con.status("stopping…"):
            stackctl.down()
        config.set_value("stack_autostart", False)
        con.print("[green]✓[/] stack stopped (WSL memory released). `augur stack up` to start again.")
    elif action == "status":
        con.print(f"SearXNG {config.get('searxng_url') or '(not set)'}: {'[green]up[/]' if stackctl.searxng_up() else '[dim]down[/]'}  ·  "
                  f"Firecrawl {config.get('firecrawl_url')}: {'[green]up[/]' if stackctl.firecrawl_up() else '[dim]down[/]'}  ·  "
                  f"autostart: {config.get('stack_autostart')}")
    elif action == "logs":
        subprocess.run(["wsl", "-d", distro, "-u", "root", "--", "bash", "-lc", "cd /opt/augur-stack && docker compose logs --tail 40"])
    else:
        con.print("[red]use setup | up | down | status | logs[/]")
        raise typer.Exit(1)


@app.command()
def share(action: str = typer.Argument("status", help="on | off | status"),
          password: Optional[str] = typer.Option(None, "--password", "-p", help="Access code (default: generated)")):
    """Password-protect the web UI so it can go on a public link (Tailscale Funnel)."""
    import secrets as _s

    ts = r"C:\Program Files\Tailscale\tailscale.exe"
    port = config.get("port")
    if action == "on":
        code = password or config.get("share_password") or "-".join(_s.choice(_WORDS) for _ in range(3)) + "-" + str(_s.randbelow(90) + 10)
        config.set_value("share_password", code)
        con.print(f"[green]✓[/] share mode on · access code: [bold]{code}[/]")
        con.print("  Settings and delete are locked on the web; at most 2 scans run at once.")
        con.print(f"  Publish it:  [bold]\"{ts}\" funnel --bg {port}[/]   (stop: [bold]\"{ts}\" funnel --https=443 off[/])")
    elif action == "off":
        config.set_value("share_password", "")
        con.print(f"[green]✓[/] share mode off. Also unpublish: [bold]\"{ts}\" funnel --https=443 off[/]")
    else:
        con.print(f"share mode: {'[green]on[/] · access code: [bold]' + str(config.get('share_password')) + '[/]' if config.get('share_password') else 'off'}")


_WORDS = """amber atlas birch cedar comet coral delta ember falcon fjord garnet harbor indigo jasper kestrel lagoon lotus maple meteor nectar
nimbus onyx orchid pepper quartz raven saffron sierra summit tango thistle topaz tundra velvet willow zephyr""".split()


def _open(pid: int | None = None):
    url = f"http://127.0.0.1:{config.get('port')}/" + (f"#/p/{pid}" if pid else "")
    webbrowser.open(url)


@app.command()
def serve(port: int = typer.Option(None, "--port", "-p"), host: str = typer.Option("127.0.0.1", "--host"),
          open_ui: bool = typer.Option(True, "--open/--no-open")):
    """Start the web UI."""
    import uvicorn

    port = port or int(config.get("port"))
    con.print(f"[bold]augur[/] UI → [bold cyan]http://{host}:{port}[/]")
    if open_ui:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}/")).start()
    uvicorn.run("augur.server:app", host=host, port=port, log_level="warning")


def main():
    app()


if __name__ == "__main__":
    main()
