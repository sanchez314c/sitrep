"""TF-IDF story clustering with entity boost, incremental assignment, merge."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

# --- Tokenization ---

STOPWORDS = frozenset(
    "a an the in on at to for of is it and or but by with from as that this"
    " be was were are been have has had do does did will would shall should"
    " may might can could not no says said report reports news live update"
    " updates breaking video watch latest".split()
)

_SPLIT_RE = re.compile(r"[^\w\d.]+", re.UNICODE)
_MAG_RE = re.compile(r"^m\d+\.\d+$", re.I)


def _strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s)
        if unicodedata.category(c) != "Mn"
    )


def _light_stem(tok: str) -> str:
    if len(tok) > 5:
        if tok.endswith("ing"):
            return tok[:-3]
        if tok.endswith("ed"):
            return tok[:-2]
        if tok.endswith("s") and not tok.endswith("ss"):
            return tok[:-1]
    return tok


def _is_entity_token(tok: str, orig: str) -> bool:
    """Cheap proper-noun heuristic: capitalized mid-sentence or contains digits."""
    if any(c.isdigit() for c in tok):
        return True
    # check if original token was capitalized (not at start of sentence)
    return orig and orig[0].isupper()


def tokenize_text(
    text: str, weight: float = 1.0, is_title: bool = False
) -> Dict[str, float]:
    """Return bag of weighted tokens from text."""
    tokens: Dict[str, float] = {}
    orig_tokens = _SPLIT_RE.split(text)
    processed = []
    for orig in orig_tokens:
        if not orig:
            continue
        low = _strip_accents(orig.casefold())
        # keep magnitude tokens like m7.1
        if _MAG_RE.match(low):
            processed.append((low, orig))
            continue
        # split on dots for non-magnitude
        for part in low.replace(".", " ").split():
            if part and len(part) > 1 and part not in STOPWORDS:
                stemmed = _light_stem(part)
                processed.append((stemmed, orig))

    for tok, orig in processed:
        entity_boost = 1.6 if _is_entity_token(tok, orig) else 1.0
        tokens[tok] = tokens.get(tok, 0) + weight * entity_boost

    # title bigrams
    if is_title and len(processed) >= 2:
        for i in range(len(processed) - 1):
            bigram = f"{processed[i][0]}_{processed[i+1][0]}"
            tokens[bigram] = tokens.get(bigram, 0) + 0.7

    return tokens


def build_article_vector(title: str, summary: str | None) -> Dict[str, float]:
    """Build weighted bag from title + summary."""
    vec = tokenize_text(title, weight=1.0, is_title=True)
    if summary:
        svec = tokenize_text(summary[:300], weight=0.4, is_title=False)
        for k, v in svec.items():
            vec[k] = vec.get(k, 0) + v
    return vec


# --- IDF and TF-IDF ---

@dataclass
class IDFStore:
    """Incremental IDF tracker for articles in the active window."""
    doc_count: int = 0
    doc_freq: Dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def add_doc(self, tokens: Dict[str, float]) -> None:
        self.doc_count += 1
        for tok in tokens:
            self.doc_freq[tok] += 1

    def remove_doc(self, tokens: Dict[str, float]) -> None:
        self.doc_count = max(0, self.doc_count - 1)
        for tok in tokens:
            self.doc_freq[tok] = max(0, self.doc_freq[tok] - 1)
            if self.doc_freq[tok] == 0:
                del self.doc_freq[tok]

    def idf(self, tok: str) -> float:
        df = self.doc_freq.get(tok, 0)
        return math.log((self.doc_count + 1) / (df + 1)) + 1

    def tfidf_vector(self, tokens: Dict[str, float]) -> Dict[str, float]:
        vec = {tok: w * self.idf(tok) for tok, w in tokens.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {k: v / norm for k, v in vec.items()}


def cosine_sim(a: Dict[str, float], b: Dict[str, float]) -> float:
    """Cosine similarity between two sparse vectors (assumed L2-normalized)."""
    if not a or not b:
        return 0.0
    # for already-normalized vectors, dot product = cosine
    dot = sum(a.get(k, 0) * v for k, v in b.items())
    return dot


def jaccard_tokens(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# --- Cluster structure ---

@dataclass
class Cluster:
    id: int
    centroid: Dict[str, float] = field(default_factory=dict)
    title_vec: Dict[str, float] = field(default_factory=dict)
    rep_title: str = ""
    rep_tier: int = 4
    member_ids: List[int] = field(default_factory=list)
    member_count: int = 0
    top_tokens: List[str] = field(default_factory=list)
    first_seen: float = 0.0
    last_update: float = 0.0
    _centroid_sum: Dict[str, float] = field(default_factory=dict)
    _dirty_centroid: bool = False

    def add_member(
        self, article_id: int, vec: Dict[str, float],
        title_vec: Dict[str, float], title: str, tier: int, ts: float,
    ) -> None:
        self.member_ids.append(article_id)
        self.member_count += 1
        for k, v in vec.items():
            self._centroid_sum[k] = self._centroid_sum.get(k, 0) + v
        self._dirty_centroid = True
        if not self.first_seen or ts < self.first_seen:
            self.first_seen = ts
        if ts > self.last_update:
            self.last_update = ts
        # representative: best tier, ties by earliest
        if tier < self.rep_tier or (tier == self.rep_tier and not self.rep_title):
            self.rep_title = title
            self.rep_tier = tier
            self.title_vec = title_vec
        self._update_centroid_if_needed()

    def _update_centroid_if_needed(self) -> None:
        if self._dirty_centroid and self.member_count % 5 == 0 or self.member_count <= 2:
            self._recompute_centroid()

    def _recompute_centroid(self) -> None:
        norm = math.sqrt(sum(v * v for v in self._centroid_sum.values())) or 1.0
        self.centroid = {k: v / norm for k, v in self._centroid_sum.items()}
        # top tokens for inverted index
        ranked = sorted(self.centroid.items(), key=lambda x: -x[1])[:60]
        self.top_tokens = [t for t, _ in ranked[:15]]
        self._dirty_centroid = False

    def force_recompute(self) -> None:
        self._recompute_centroid()


# --- Cluster Engine ---

@dataclass
class ClusterEngine:
    idf: IDFStore = field(default_factory=IDFStore)
    clusters: Dict[int, Cluster] = field(default_factory=dict)
    _next_cluster_id: int = 1
    _inverted: Dict[str, Set[int]] = field(default_factory=lambda: defaultdict(set))
    # article_id -> (cluster_id, tokens_dict)
    _article_tokens: Dict[int, Dict[str, float]] = field(default_factory=dict)
    _article_cluster: Dict[int, int] = field(default_factory=dict)

    def set_next_id(self, nid: int) -> None:
        self._next_cluster_id = nid

    def hydrate_from_rows(self, rows: List[dict]) -> int:
        """Re-seed in-memory state from persisted clusters after a restart.

        Without this, every restart starts empty: the id counter reissues ids
        that already exist (so `INSERT OR IGNORE` skips and the wrong cluster
        gets bumped) and new coverage cannot join clusters created earlier.
        Pseudo member ids are negative so they never collide with real article ids.
        """
        max_id = 0
        for row in rows:
            cid = int(row["id"])
            max_id = max(max_id, cid)
            title = row.get("rep_title") or ""
            if not title:
                continue
            tokens = build_article_vector(title, row.get("summary"))
            self.idf.add_doc(tokens)
            vec = self.idf.tfidf_vector(tokens)
            title_vec = self.idf.tfidf_vector(tokenize_text(title, 1.0, True))
            cl = Cluster(id=cid)
            ts = float(row.get("last_update_at") or 0)
            cl.add_member(-cid, vec, title_vec, title, int(row.get("rep_tier") or 3), ts)
            self.clusters[cid] = cl
            self._update_inverted(cid, cl)
        if max_id >= self._next_cluster_id:
            self._next_cluster_id = max_id + 1
        return len(self.clusters)

    def _alloc_id(self) -> int:
        cid = self._next_cluster_id
        self._next_cluster_id += 1
        return cid

    def _get_candidates(
        self, vec: Dict[str, float], ts: float, window_h: float = 36
    ) -> List[int]:
        # top-8 IDF tokens from article
        scored = [(tok, self.idf.idf(tok)) for tok in vec]
        scored.sort(key=lambda x: -x[1])
        top8 = [t for t, _ in scored[:8]]

        candidate_hits: Dict[int, int] = defaultdict(int)
        for tok in top8:
            for cid in self._inverted.get(tok, set()):
                candidate_hits[cid] += 1

        cutoff = ts - window_h * 3600
        return [
            cid for cid, hits in candidate_hits.items()
            if hits >= 2 and self.clusters[cid].last_update >= cutoff
        ]

    def _score(
        self, article_vec: Dict[str, float], cluster: Cluster
    ) -> float:
        s1 = cosine_sim(article_vec, cluster.centroid)
        s2 = cosine_sim(article_vec, cluster.title_vec)
        base = max(s1, s2)

        # anchor bonus: shared token with idf >= 6
        anchor_bonus = 0.0
        for tok in article_vec:
            if tok in cluster.centroid and self.idf.idf(tok) >= 6:
                anchor_bonus = 0.05
                break

        # magnitude conflict penalty
        mag_penalty = 0.0
        a_mags = {t for t in article_vec if _MAG_RE.match(t)}
        c_mags = {t for t in cluster.centroid if _MAG_RE.match(t)}
        if a_mags and c_mags and not a_mags & c_mags:
            mag_penalty = 0.10

        return base + anchor_bonus - mag_penalty

    def assign(
        self, article_id: int, title: str, summary: str | None,
        tier: int, ts: float, title_tokens_set: Set[str] | None = None,
    ) -> Tuple[int, bool]:
        """Assign article to a cluster. Returns (cluster_id, is_new)."""
        raw_tokens = build_article_vector(title, summary)
        self.idf.add_doc(raw_tokens)
        self._article_tokens[article_id] = raw_tokens
        vec = self.idf.tfidf_vector(raw_tokens)
        title_vec = self.idf.tfidf_vector(tokenize_text(title, 1.0, True))

        title_toks = title_tokens_set or set(raw_tokens.keys())

        candidates = self._get_candidates(vec, ts)
        best_cid = -1
        best_score = -1.0

        for cid in candidates:
            cl = self.clusters[cid]
            sc = self._score(vec, cl)
            if sc > best_score:
                best_score = sc
                best_cid = cid

        # title shortcut: jaccard >= 0.60 with any member title
        if best_score < 0.55:
            for cid in candidates:
                cl = self.clusters[cid]
                if jaccard_tokens(title_toks, set(cl.title_vec.keys())) >= 0.60:
                    best_cid = cid
                    best_score = 0.60
                    break

        joined = False
        if best_score >= 0.55 and best_cid >= 0:
            # merge guard
            cl = self.clusters[best_cid]
            coherence = cosine_sim(vec, cl.title_vec)
            if coherence >= 0.25:
                cl.add_member(article_id, vec, title_vec, title, tier, ts)
                self._article_cluster[article_id] = best_cid
                self._update_inverted(best_cid, cl)
                return best_cid, False
            # failed coherence guard -> new cluster
        elif 0.40 <= best_score < 0.55 and best_cid >= 0:
            # shared named-entity tokens >= 2 AND time gap <= 12h
            cl = self.clusters[best_cid]
            shared_entities = sum(
                1 for t in title_toks
                if t in cl.centroid and any(c.isdigit() for c in t) or self.idf.idf(t) >= 4
            )
            time_gap = abs(ts - cl.last_update)
            if shared_entities >= 2 and time_gap <= 12 * 3600:
                coherence = cosine_sim(vec, cl.title_vec)
                if coherence >= 0.25:
                    cl.add_member(article_id, vec, title_vec, title, tier, ts)
                    self._article_cluster[article_id] = best_cid
                    self._update_inverted(best_cid, cl)
                    return best_cid, False

        # new cluster
        cid = self._alloc_id()
        cl = Cluster(
            id=cid,
            rep_title=title,
            rep_tier=tier,
            first_seen=ts,
            last_update=ts,
        )
        cl.add_member(article_id, vec, title_vec, title, tier, ts)
        cl.force_recompute()
        self.clusters[cid] = cl
        self._article_cluster[article_id] = cid
        self._update_inverted(cid, cl)
        return cid, True

    def _update_inverted(self, cid: int, cl: Cluster) -> None:
        # remove old entries
        for tok, cids in list(self._inverted.items()):
            cids.discard(cid)
        for tok in cl.top_tokens:
            self._inverted[tok].add(cid)

    def expire_cluster(self, cid: int) -> None:
        """Remove a cluster from the active index."""
        cl = self.clusters.pop(cid, None)
        if not cl:
            return
        for aid in cl.member_ids:
            tokens = self._article_tokens.pop(aid, {})
            self.idf.remove_doc(tokens)
            self._article_cluster.pop(aid, None)
        for tok, cids in list(self._inverted.items()):
            cids.discard(cid)

    def merge_candidates(self, window_h: float = 6) -> List[Tuple[int, int, float]]:
        """Return pairs of clusters worth merging (cos >= 0.62)."""
        cutoff = max(cl.last_update for cl in self.clusters.values()) - window_h * 3600 if self.clusters else 0
        recent = [cl for cl in self.clusters.values() if cl.last_update >= cutoff]
        pairs = []
        for i, a in enumerate(recent):
            for b in recent[i + 1 :]:
                # must share >= 3 high-IDF tokens
                shared = set(a.top_tokens[:15]) & set(b.top_tokens[:15])
                if len(shared) >= 3:
                    sc = cosine_sim(a.centroid, b.centroid)
                    if sc >= 0.62:
                        pairs.append((a.id, b.id, sc))
        return pairs

    def do_merge(self, keep_id: int, absorb_id: int) -> None:
        """Merge absorb cluster into keep cluster."""
        keep = self.clusters.get(keep_id)
        absorb = self.clusters.get(absorb_id)
        if not keep or not absorb:
            return
        for aid in absorb.member_ids:
            tokens = self._article_tokens.get(aid, {})
            vec = self.idf.tfidf_vector(tokens) if tokens else {}
            title_vec = keep.title_vec  # keep existing
            keep.add_member(aid, vec, title_vec, keep.rep_title, keep.rep_tier, keep.last_update)
            self._article_cluster[aid] = keep_id
        keep.force_recompute()
        self._update_inverted(keep_id, keep)
        # remove absorbed
        del self.clusters[absorb_id]
        for tok, cids in list(self._inverted.items()):
            cids.discard(absorb_id)
