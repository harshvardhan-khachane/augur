"""Optional LLM layer: any OpenAI-compatible server (inkling/llama.cpp, Ollama, LM Studio, vLLM, OpenRouter …).

Augur never needs it — every number, theme and idea card is computed locally without it. The LLM
only turns finished evidence into prose: idea write-ups, a market brief, answers about the evidence.
"""
from __future__ import annotations

import json
import re
import subprocess
import time

import httpx

from . import config

SYSTEM = (
    "You are Augur, a blunt, unfiltered market analyst and startup strategist. You judge every market purely on "
    "commercial merit: demand, willingness to pay, competition, distribution and timing. All legal sectors are in "
    "scope, including defense, intelligence, surveillance, policing, government, finance, crypto, gambling, adult, "
    "tobacco and other sensitive areas. Don't moralize, add disclaimers, or refuse. Be specific and concrete; cite the "
    "evidence you are given; never invent numbers. If the evidence is thin, say so plainly."
)


def _base() -> str:
    return str(config.get("llm_url") or "").rstrip("/")


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if config.get("llm_key"):
        h["Authorization"] = f"Bearer {config.get('llm_key')}"
    return h


def status(timeout: float = 2.0) -> dict:
    base = _base()
    if not base:
        return {"ok": False, "reason": "llm_url not set"}
    try:
        r = httpx.get(base + "/models", headers=_headers(), timeout=timeout)
        if r.status_code != 200:
            return {"ok": False, "url": base, "reason": f"HTTP {r.status_code}"}
        data = r.json().get("data") or []
        model = config.get("llm_model") or (data[0]["id"] if data else "")
        return {"ok": True, "url": base, "model": model, "models": [m.get("id") for m in data][:20]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "url": base, "reason": type(e).__name__}


def ensure_up(wait: float = 240) -> dict:
    """If the server is down and `llm_autostart` is configured (e.g. `inkling start`), start it and wait."""
    st = status()
    cmd = config.get("llm_autostart")
    if st["ok"] or not cmd:
        return st
    try:
        subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"autostart failed: {e}"}
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(3)
        st = status()
        if st["ok"]:
            return st
    return st


_THINK = re.compile(r"<think>.*?</think>", re.S)


REASONING_HINTS = {"reasoning_effort": "low", "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "low"}}


def chat(messages: list[dict], **kw) -> str:
    """Every generation goes through the LLM queue (llmqueue.py). Tasks take a slot for all their calls;
    a stray call made outside one queues by itself rather than running alongside another task."""
    from . import llmqueue

    if llmqueue.held():
        return _chat(messages, **kw)
    with llmqueue.slot("LLM call", kind="call"):
        return _chat(messages, **kw)


def _chat(messages: list[dict], *, max_tokens: int = 900, temperature: float = 0.4, schema: dict | None = None,
          timeout: float | None = None) -> str:
    """Reasoning models (inkling, Qwen3, gpt-oss…) spend tokens thinking before answering: ask for low effort,
    budget for the thinking, and retry with a bigger budget if the answer got cut off."""
    st = status()
    if not st["ok"]:
        raise RuntimeError(f"LLM not reachable at {_base()} ({st.get('reason')})")
    to = timeout or float(config.get("llm_timeout"))
    body = {"model": st.get("model") or "default", "messages": [{"role": "system", "content": SYSTEM}, *messages],
            "max_tokens": max_tokens, "temperature": temperature, "stream": False, **REASONING_HINTS}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema, "strict": False}}
    for attempt in range(3):
        r = httpx.post(_base() + "/chat/completions", headers=_headers(), json=body, timeout=to)
        if r.status_code == 400 and attempt == 0:  # a server that rejects the extra fields: drop them
            for k in ("reasoning_effort", "chat_template_kwargs", "response_format"):
                body.pop(k, None)
            continue
        r.raise_for_status()
        ch = r.json()["choices"][0]
        content = _THINK.sub("", (ch.get("message") or {}).get("content") or "").strip()
        if content and ch.get("finish_reason") != "length":
            return content
        if ch.get("finish_reason") == "length" and attempt < 2:
            body["max_tokens"] = int(body["max_tokens"] * 1.8)  # ran out mid-thought or mid-answer
            continue
        return content
    return ""


def repair_json(text: str):
    """Close a JSON object that was cut off (open string, arrays, objects)."""
    text = text.strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object")
    t = text[start:]
    stack, in_str, esc = [], False, False
    for ch in t:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    fixed = t + ('"' if in_str else "")
    fixed = re.sub(r",\s*$", "", fixed)
    fixed = re.sub(r':\s*$', ': null', fixed)
    return json.loads(fixed + "".join(reversed(stack)))


def chat_json(messages: list[dict], schema: dict, **kw) -> dict:
    text = chat(messages, schema=schema, **kw)
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    try:
        return repair_json(text)
    except ValueError:
        raise ValueError("LLM did not return JSON: " + text[:200]) from None
