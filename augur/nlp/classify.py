"""The signal classifier: 3 layers, blended.

  1. rules       (signals.py)  — precise, instant
  2. embeddings  — cosine to label prototypes, plus YOUR trained head once you label ~20 docs
  3. Laya        — optional local decision model (convaiinnovations/laya) on the top candidates

Labels: pain, wish, ask, switch, wtp, praise, info.
"""
from __future__ import annotations

import pickle
import threading
import time

import numpy as np

from .. import config, store
from . import embed as E
from .signals import DEMAND, LABELS

PROTOTYPES = {
    "pain": [
        "This is so frustrating, it keeps breaking and wastes hours of my time.",
        "I hate how complicated and slow this whole process is.",
        "The biggest problem we have is doing this manually every single week.",
        "It's a nightmare to manage, nothing works properly.",
        "The app is buggy and unreliable and support never answers.",
        "Way too expensive for what it does, the pricing is a ripoff.",
        "I spend so much time on this tedious task every day.",
        "Terrible experience, it lost my data and I had to redo everything.",
    ],
    "wish": [
        "I wish there was an app that did this automatically.",
        "Someone should build a tool for this, I would use it every day.",
        "Why is there no simple product that solves this?",
        "It would be amazing if it could also do this one thing.",
        "I'd love a tool that combines these two things in one place.",
        "There has to be a better way to do this.",
        "Please add this feature, it's the only thing missing.",
    ],
    "ask": [
        "Is there a tool or app that can do this?",
        "Can anyone recommend good software for this?",
        "What do you all use to manage this?",
        "Looking for a service that handles this for a small business.",
        "Does anyone know of an app that does this?",
        "Any recommendations for a tool to track this?",
    ],
    "switch": [
        "Looking for an alternative to this product, it got too expensive.",
        "We switched away from them after the price increase.",
        "I'm cancelling my subscription and moving to something else.",
        "What's a good replacement now that they killed the free plan?",
        "Thinking of migrating off this platform, any suggestions?",
    ],
    "wtp": [
        "I would happily pay for a tool that does this.",
        "Take my money, I'd pay $20 a month for this.",
        "We pay thousands per year for this software and it's worth it.",
        "Worth paying for if it saves me time.",
        "I'd pay for a premium version without these limits.",
    ],
    "praise": [
        "I love this app, it works perfectly.",
        "This tool is amazing and saved me so much time.",
        "Highly recommend it, best purchase I've made.",
        "Works great, the team did an excellent job.",
        "Five stars, does exactly what I need.",
        "Honestly this product is great, works perfectly for my business.",
    ],
    "info": [
        "The company announced a new product release today.",
        "Here is how the protocol works under the hood.",
        "The article explains the history of the industry.",
        "Version 2.0 adds support for new file formats.",
        "This is a general discussion about the topic.",
        "The quarterly report shows revenue growth.",
        "The startup raised a funding round led by investors.",
    ],
}
TEMP = 0.035
RULE_BOOST = 0.07


# --------------------------------------------------------------------------- layer 2a: prototypes
_proto: dict = {}


def _prototypes():
    if not _proto:
        labels, texts = [], []
        for lab, ss in PROTOTYPES.items():
            labels += [lab] * len(ss)
            texts += ss
        _proto["labels"] = np.array(labels)
        _proto["P"] = E.embed(texts)
    return _proto["labels"], _proto["P"]


def proto_scores(X: np.ndarray) -> np.ndarray:
    labels, P = _prototypes()
    S = X @ P.T
    out = np.zeros((X.shape[0], len(LABELS)), dtype=np.float32)
    for j, lab in enumerate(LABELS):
        cols = S[:, labels == lab]
        k = min(2, cols.shape[1])
        out[:, j] = np.sort(cols, axis=1)[:, -k:].mean(axis=1)
    return out


def softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(axis=1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=1, keepdims=True)


# --------------------------------------------------------------------------- layer 2b: your head
HEAD_PATH = config.DATA / "head.pkl"
_head: dict = {"model": None, "mtime": 0}


def head():
    try:
        mt = HEAD_PATH.stat().st_mtime
    except OSError:
        return None
    if _head["model"] is None or mt != _head["mtime"]:
        with open(HEAD_PATH, "rb") as f:
            _head["model"] = pickle.load(f)
        _head["mtime"] = mt
    return _head["model"]


def train_head() -> dict:
    """Train a logistic-regression head on every label you've given (all projects share it)."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import cross_val_score

    rows = store.q("SELECT text, label FROM labels")
    labs = [r["label"] for r in rows]
    if len(rows) < 12 or len(set(labs)) < 2:
        return {"ok": False, "reason": f"need ≥12 labels across ≥2 classes (have {len(rows)})"}
    X = E.embed([r["text"] for r in rows])
    clf = LogisticRegression(max_iter=2000, class_weight="balanced", C=4.0)
    acc = None
    if len(rows) >= 30 and min(labs.count(l) for l in set(labs)) >= 3:
        acc = float(cross_val_score(clf, X, labs, cv=3).mean())
    clf.fit(X, labs)
    config.DATA.mkdir(parents=True, exist_ok=True)
    with open(HEAD_PATH, "wb") as f:
        pickle.dump({"clf": clf, "n": len(rows), "acc": acc, "trained_at": time.time(), "model": E.model_name()}, f)
    return {"ok": True, "n": len(rows), "classes": sorted(set(labs)), "cv_accuracy": acc}


def head_probs(X: np.ndarray) -> np.ndarray | None:
    h = head()
    if not h or h.get("model") != E.model_name():
        return None
    clf = h["clf"]
    p = clf.predict_proba(X)
    out = np.zeros((X.shape[0], len(LABELS)), dtype=np.float32)
    for j, c in enumerate(clf.classes_):
        if c in LABELS:
            out[:, LABELS.index(c)] = p[:, j]
    return out


# --------------------------------------------------------------------------- layer 3: Laya
LAYA_QUESTIONS = {
    "signal": {"type": "choice", "instructions": "What is the author mainly expressing about products, tools or services?",
               "criteria": {"pain": "complaining about a problem, frustration, something broken, slow, tedious or too expensive",
                            "wish": "wishing a product or feature existed, or saying someone should build it",
                            "ask": "asking for a tool, app, service or recommendation",
                            "switch": "looking for an alternative, cancelling, or leaving a product",
                            "wtp": "saying they would pay, or talking about what they pay",
                            "praise": "praising a product or tool that works well",
                            "info": "neutral news, explanation, or unrelated chatter"}},
    "would_pay": {"type": "noul", "instructions": "Does the author say they would pay, or already pay, for a solution?"},
}
_laya: dict = {"agent": None, "error": None}
_laya_lock = threading.Lock()


def laya_installed() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("laya") is not None
    except Exception:  # noqa: BLE001
        return False


def laya_enabled() -> bool:
    mode = str(config.get("use_laya")).lower()
    if mode == "off":
        return False
    return laya_installed()


def _laya_agent():
    with _laya_lock:
        if _laya["agent"] is None and _laya["error"] is None:
            try:
                import os
                os.environ.setdefault("HF_HOME", str(config.MODELS_DIR / "hf"))
                import warnings

                import torch
                torch.set_num_threads(max(2, min(8, (os.cpu_count() or 8) // 2)))  # physical cores; SMT hurts here
                import laya
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    _laya["agent"] = laya.Agent(str(config.get("laya_model")), device="cpu")
            except Exception as e:  # noqa: BLE001
                _laya["error"] = str(e)
    return _laya["agent"]


def _choice_probs(ans: dict) -> dict[str, float]:
    for k in ("probabilities", "probs", "distribution", "scores"):
        v = ans.get(k)
        if isinstance(v, dict) and v:
            return {str(a): float(b) for a, b in v.items()}
    ch = ans.get("choice")
    conf = float(ans.get("confidence") or ans.get("probability") or 0.6)
    return {ch: conf} if ch else {}


def _score_value(ans: dict, n_levels: int = 4) -> float | None:
    # laya returns {"score": 1.31, "legend": {"0": ..., "3": ...}} — an expected level on 0..n-1
    v = ans.get("score")
    if isinstance(v, (int, float)):
        levels = len(ans.get("legend") or {}) or n_levels
        return max(0.0, min(1.0, float(v) / max(1, levels - 1)))
    ch = ans.get("choice")
    crit = ["none", "mild", "strong", "severe"]
    if ch in crit:
        return crit.index(ch) / (len(crit) - 1)
    return None


def snippet(text: str, n: int = 520) -> str:
    """The signal-dense window of a long post: the strongest cue sentence plus neighbours, up to n chars.
    Laya's cost grows with length; the decision almost always lives in one or two sentences."""
    import re

    from .signals import RULES

    if len(text) <= n:
        return text
    sents = [x for x in re.split(r"(?<=[.!?])\s+|\n+", text) if x.strip()]
    if len(sents) <= 1:
        return text[:n]
    pats = [p for lab in ("pain", "wish", "ask", "switch", "wtp", "praise") for p, _ in RULES[lab]]
    scores = [sum(1 for p in pats if p.search(x)) for x in sents]
    i = max(range(len(sents)), key=lambda k: (scores[k], -k))
    lo = hi = i
    out = sents[i]
    while True:
        grew = False
        if hi + 1 < len(sents) and len(out) + len(sents[hi + 1]) + 1 <= n:
            hi += 1
            out = out + " " + sents[hi]
            grew = True
        if lo - 1 >= 0 and len(out) + len(sents[lo - 1]) + 1 <= n:
            lo -= 1
            out = sents[lo] + " " + out
            grew = True
        if not grew:
            break
    return out[:n]


def laya_classify(texts: list[str], progress=None) -> list[dict] | None:
    agent = _laya_agent()
    if agent is None:
        return None
    out = []
    bs = 8
    for i in range(0, len(texts), bs):
        part = [snippet(t) for t in texts[i:i + bs]]
        try:
            res = agent.predict_batch(part, LAYA_QUESTIONS, batch_size=bs)
        except Exception as e:  # noqa: BLE001
            _laya["error"] = str(e)
            return out or None
        for r in res:
            a = r.get("answers", {})
            sig = a.get("signal", {})
            out.append({"probs": _choice_probs(sig), "choice": sig.get("choice"),
                        "abstain": bool(sig.get("abstain")), "intensity": _score_value(a.get("intensity", {})),
                        "would_pay": float(a.get("would_pay", {}).get("noul") or 0.0)})
        if progress:
            progress(min(i + bs, len(texts)), len(texts))
    return out


def laya_status() -> dict:
    return {"installed": laya_installed(), "enabled": laya_enabled(), "loaded": _laya["agent"] is not None,
            "error": _laya["error"], "model": config.get("laya_model")}


# --------------------------------------------------------------------------- blend
def classify(X: np.ndarray, rule_hits: list[dict]) -> np.ndarray:
    """Layer 1 + 2 → probability matrix (n × LABELS)."""
    z = proto_scores(X)
    for i, hits in enumerate(rule_hits):
        for lab, w in hits.items():
            z[i, LABELS.index(lab)] += RULE_BOOST * min(w, 2.0)
    p = softmax(z / TEMP)
    hp = head_probs(X)
    if hp is not None:
        w = min(0.7, 0.3 + head()["n"] / 400)
        p = (1 - w) * p + w * hp
    return p


def blend_laya(p_row: np.ndarray, lay: dict, weight: float = 0.45) -> np.ndarray:
    lp = np.zeros(len(LABELS), dtype=np.float32)
    for k, v in (lay.get("probs") or {}).items():
        if k in LABELS:
            lp[LABELS.index(k)] = v
    if lp.sum() <= 0 or lay.get("abstain"):
        return p_row
    lp = lp / lp.sum()
    return (1 - weight) * p_row + weight * lp


def is_demand(label: str) -> bool:
    return label in DEMAND
