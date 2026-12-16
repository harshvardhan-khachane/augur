"""Local sentence embeddings (fastembed / ONNX, no torch) with a persistent per-text cache."""
from __future__ import annotations

import hashlib
import os
import threading

import numpy as np

from .. import config, store

_model = None
MAX_CHARS = 1200  # ≈300 tokens: the signal is almost always up front, and attention cost is quadratic
_lock = threading.Lock()


def model_name() -> str:
    return str(config.get("embed_model"))


REL_THRESHOLDS = {"all-MiniLM-L6-v2": 0.33, "bge-small-en-v1.5": 0.56, "paraphrase-multilingual-MiniLM-L12-v2": 0.36}


def rel_threshold() -> float:
    """Cosine cut-off for 'about the topic'; calibrated per model on real scans."""
    return REL_THRESHOLDS.get(model_name().split("/")[-1], 0.35)


def _load():
    global _model
    with _lock:
        if _model is None:
            os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            from fastembed import TextEmbedding

            config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
            _model = TextEmbedding(model_name(), cache_dir=str(config.MODELS_DIR), threads=max(2, (os.cpu_count() or 8) - 2))
    return _model


def _key(text: str) -> str:
    return hashlib.sha1((model_name() + "\x00" + text[:MAX_CHARS]).encode("utf-8", "replace")).hexdigest()


def _norm(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1
    return (m / n).astype(np.float32)


def embed(texts: list[str], progress=None) -> np.ndarray:
    if not texts:
        return np.zeros((0, 384), dtype=np.float32)
    keys = [_key(t) for t in texts]
    found: dict[str, np.ndarray] = {}
    c = store.conn()
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        rows = c.execute(f"SELECT key, vec FROM emb_cache WHERE key IN ({','.join('?' * len(chunk))})", chunk).fetchall()
        for k, v in rows:
            found[k] = np.frombuffer(v, dtype=np.float32)
    missing = [(k, t) for k, t in zip(keys, texts) if k not in found]
    if missing:
        m = _load()
        # sort by length so batches pad to similar sizes (≈3x faster on mixed short/long text)
        uniq = sorted(dict(missing).items(), key=lambda kv: len(kv[1]))
        batch = 128
        for i in range(0, len(uniq), batch):
            part = uniq[i:i + batch]
            vecs = list(m.embed([t[:MAX_CHARS] for _, t in part], batch_size=32))
            rows = []
            for (k, _), v in zip(part, vecs):
                v = np.asarray(v, dtype=np.float32)
                found[k] = v
                rows.append((k, v.tobytes()))
            c.executemany("INSERT OR REPLACE INTO emb_cache(key, vec) VALUES(?,?)", rows)
            c.commit()
            if progress:
                progress(min(i + batch, len(uniq)), len(uniq))
    return _norm(np.vstack([found[k] for k in keys]))


def embed_query(text: str) -> np.ndarray:
    m = _load()
    try:
        v = next(iter(m.query_embed([text])))
    except AttributeError:
        v = next(iter(m.embed([text])))
    return _norm(np.asarray(v, dtype=np.float32)[None, :])[0]
