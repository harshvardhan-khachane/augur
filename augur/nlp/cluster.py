"""Group demand signals into problem themes (PCA → HDBSCAN, agglomerative fallback) and name them with c-TF-IDF."""
from __future__ import annotations

import re

import numpy as np

from ..sources.base import STOP

EXTRA_STOP = set("""like just really get got would could also even much many lot lots thing things way ways use used using one
make makes made need needs want wants know think going go good great people time year years day days work works working
well still actually something someone anyone everything every always never ever already yeah yes sure maybe probably pretty
quite bit kind sort able since though without within across around back first last next another able let lets see seems
im ive dont doesnt cant isnt wont didnt youre theyre thats theres heres https http www com html amp quot gt lt nbsp etc
hn ask show comment comments post posts thread reddit app application apps review reviews star stars please thanks thank
don didn doesn isn wasn aren couldn wouldn shouldn won ve ll re built build building now new try tried trying put take took
give gave say said says tell told look looking looks feel felt keep kept start started end ended part whole sure right left
lot isn often usually maybe perhaps definitely literally basically honestly simply instead rather else via per de la el
""".split())


def _tokens_stop(topic: str) -> list[str]:
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

    words = {w.lower() for w in re.findall(r"[a-zA-Z][a-zA-Z'-]+", topic or "")}
    words |= {w.rstrip("s") for w in words} | {w + "s" for w in words}
    return sorted(STOP | EXTRA_STOP | set(ENGLISH_STOP_WORDS) | words)


def cluster(X: np.ndarray, min_size: int | None = None) -> np.ndarray:
    """Returns a label per row; -1 = noise."""
    n = X.shape[0]
    if n < 6:
        return np.zeros(n, dtype=int) if n else np.array([], dtype=int)
    from sklearn.cluster import HDBSCAN, AgglomerativeClustering
    from sklearn.decomposition import PCA

    mcs = min_size or max(4, int(round(n / 80)))
    dims = min(24, n - 1, X.shape[1])
    Z = PCA(n_components=dims, random_state=0).fit_transform(X)
    Z = Z / (np.linalg.norm(Z, axis=1, keepdims=True) + 1e-9)
    labels = HDBSCAN(min_cluster_size=mcs, min_samples=max(2, mcs // 3), cluster_selection_method="leaf").fit_predict(Z)
    k = len(set(labels)) - (1 if -1 in labels else 0)
    noise = float(np.mean(labels == -1))
    want = max(3, int(np.sqrt(n) / 3))
    biggest = max((np.sum(labels == c) for c in set(labels) if c != -1), default=n)
    if k < want or noise > 0.7 or biggest > 0.4 * n:
        # spherical k-means: predictable granularity for idea generation; far-from-centroid docs become noise
        from sklearn.cluster import KMeans

        target = int(np.clip(round(np.sqrt(n / 2.5)), 3, 24))
        km = KMeans(n_clusters=target, n_init=4, random_state=0).fit(X)
        labels = km.labels_.copy()
        C = km.cluster_centers_ / (np.linalg.norm(km.cluster_centers_, axis=1, keepdims=True) + 1e-9)
        sims = np.einsum("ij,ij->i", X, C[labels])
        labels[sims < 0.3] = -1
        counts = np.bincount(labels[labels >= 0], minlength=target)
        labels = np.array([l if l >= 0 and counts[l] >= max(3, mcs // 2) else -1 for l in labels])
    else:
        # pull noise points into the nearest theme when they're close enough
        cents = {c: X[labels == c].mean(axis=0) for c in set(labels) if c != -1}
        cids = list(cents)
        C = np.vstack([cents[c] / (np.linalg.norm(cents[c]) + 1e-9) for c in cids])
        for i in np.where(labels == -1)[0]:
            s = C @ X[i]
            j = int(np.argmax(s))
            if s[j] >= 0.72:
                labels[i] = cids[j]
    # renumber 0..k-1 by size
    uniq = [c for c in sorted(set(labels), key=lambda c: -np.sum(labels == c)) if c != -1]
    remap = {c: i for i, c in enumerate(uniq)}
    return np.array([remap.get(l, -1) for l in labels])


def keyphrases(texts_by_cluster: dict[int, list[str]], topic: str, top: int = 8) -> dict[int, list[str]]:
    """c-TF-IDF (BERTopic-style): what makes each cluster's vocabulary distinct."""
    from sklearn.feature_extraction.text import CountVectorizer

    ids = sorted(texts_by_cluster)
    if not ids:
        return {}
    docs = [" ".join(texts_by_cluster[i]) for i in ids]
    try:
        cv = CountVectorizer(ngram_range=(1, 3), stop_words=_tokens_stop(topic), min_df=1, max_df=0.9 if len(ids) > 3 else 1.0,
                             token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9+#.-]{2,}\b", max_features=40000)
        M = cv.fit_transform(docs).astype(np.float64)
    except ValueError:
        return {i: [] for i in ids}
    vocab = np.array(cv.get_feature_names_out())
    tf = M.multiply(1.0 / (M.sum(axis=1) + 1e-9)).tocsr()
    A = M.sum() / max(1, len(ids))
    f = np.asarray(M.sum(axis=0)).ravel()
    idf = np.log(1 + A / (f + 1e-9))
    W = tf.multiply(idf).tocsr()
    boost = np.array([1.0 + 1.1 * t.count(" ") for t in vocab])
    W = W.multiply(boost).tocsr()
    # n-grams must appear in ≥2 docs of the cluster to count (kills one-off phrases)
    out = {}
    for row, cid in enumerate(ids):
        scores = W.getrow(row).toarray().ravel()
        order = np.argsort(-scores)
        chosen: list[str] = []
        joined = [t.lower() for t in texts_by_cluster[cid]]
        for j in order[:400]:
            term = vocab[j]
            if scores[j] <= 0:
                break
            need = 3 if len(joined) >= 15 else 2  # a phrase must recur across posts, not be one person's wording
            if " " in term and sum(term in t for t in joined) < need:
                continue
            if any(term in c or c in term for c in chosen):
                # prefer the longer phrase if it's at least as frequent
                continue
            chosen.append(term)
            if len(chosen) >= top:
                break
        out[cid] = chosen
    return out


def best_sentence(text: str, cues: re.Pattern | None = None, max_len: int = 280, keywords: list[str] | None = None) -> str:
    """The most quotable sentence: carries a signal, says something specific, and is on-theme."""
    sents = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    sents = [s.strip() for s in sents if 25 <= len(s.strip()) <= 600]
    if not sents:
        return text[:max_len]
    kws = [k.lower() for k in (keywords or [])]

    def score(i_s):
        i, s = i_s
        low = s.lower()
        sc = 1.5 * min(len(cues.findall(s)), 2) if cues is not None else 0.0
        sc += 1.2 * sum(1 for k in kws if k in low)
        sc += min(len(s), 220) / 110  # specific sentences are longer
        sc += 0.6 if re.search(r"\d", s) else 0  # numbers make quotes concrete
        sc -= 0.8 if len(s) < 50 else 0
        return sc

    i, s = max(enumerate(sents), key=score)
    # a short sentence reads better with its neighbour
    if len(s) < 90 and i + 1 < len(sents) and len(s) + len(sents[i + 1]) < max_len:
        s = s + " " + sents[i + 1]
    return s if len(s) <= max_len else s[:max_len].rsplit(" ", 1)[0] + "…"
