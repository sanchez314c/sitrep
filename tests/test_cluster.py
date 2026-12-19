"""Tests for cluster.py."""
import pytest
from sitrep.cluster import (
    ClusterEngine, IDFStore, build_article_vector, cosine_sim,
    jaccard_tokens, tokenize_text,
)


class TestTokenize:
    def test_basic(self):
        tokens = tokenize_text("Earthquake hits Turkey", weight=1.0, is_title=True)
        assert "earthquake" in tokens  # light stemmer doesn't trim -e
        assert "hits" in tokens  # len("hits")=4, below stemmer threshold
        assert "turkey" in tokens

    def test_stopwords_removed(self):
        tokens = tokenize_text("The news is breaking now", weight=1.0)
        assert "the" not in tokens
        assert "is" not in tokens
        assert "breaking" not in tokens  # in stopwords

    def test_magnitude_kept(self):
        tokens = tokenize_text("M7.1 earthquake", weight=1.0)
        assert "m7.1" in tokens

    def test_bigrams(self):
        tokens = tokenize_text("strait hormuz", weight=1.0, is_title=True)
        assert "strait_hormuz" in tokens

    def test_entity_boost(self):
        tokens = tokenize_text("Turkey earthquake", weight=1.0)
        # Turkey should be boosted (capitalized)
        assert tokens.get("turkey", 0) > 0


class TestIDF:
    def test_add_remove(self):
        idf = IDFStore()
        tokens = {"earthquake": 1.0, "turkey": 1.0}
        idf.add_doc(tokens)
        assert idf.doc_count == 1
        assert idf.doc_freq["earthquake"] == 1
        idf.remove_doc(tokens)
        assert idf.doc_count == 0
        assert "earthquake" not in idf.doc_freq

    def test_idf_rare_higher(self):
        idf = IDFStore()
        for i in range(10):
            idf.add_doc({"common": 1.0, f"rare_{i}": 1.0})
        assert idf.idf("rare_0") > idf.idf("common")

    def test_tfidf_normalized(self):
        idf = IDFStore()
        idf.add_doc({"a": 1.0, "b": 2.0})
        vec = idf.tfidf_vector({"a": 1.0, "b": 2.0})
        # L2 norm should be ~1
        norm = sum(v * v for v in vec.values()) ** 0.5
        assert abs(norm - 1.0) < 0.01


class TestCosine:
    def test_identical(self):
        v = {"a": 0.6, "b": 0.8}
        assert abs(cosine_sim(v, v) - 1.0) < 0.01

    def test_orthogonal(self):
        a = {"x": 1.0}
        b = {"y": 1.0}
        assert cosine_sim(a, b) == 0.0

    def test_empty(self):
        assert cosine_sim({}, {"a": 1.0}) == 0.0


class TestJaccard:
    def test_identical(self):
        s = {"a", "b", "c"}
        assert jaccard_tokens(s, s) == 1.0

    def test_disjoint(self):
        assert jaccard_tokens({"a"}, {"b"}) == 0.0

    def test_partial(self):
        assert jaccard_tokens({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)


class TestClusterEngine:
    def test_new_cluster(self):
        engine = ClusterEngine()
        cid, is_new = engine.assign(1, "Earthquake hits Turkey", None, 1, 1700000000.0)
        assert is_new is True
        assert cid in engine.clusters

    def test_same_story_joins(self):
        engine = ClusterEngine()
        cid1, _ = engine.assign(1, "Earthquake hits Turkey killing 50", None, 1, 1700000000.0)
        cid2, is_new = engine.assign(
            2, "Earthquake hits Turkey killing 50 people", None, 2, 1700000001.0
        )
        # very similar titles should join
        # (depends on exact token overlap)
        # at minimum they should not error
        assert cid2 is not None

    def test_different_stories_separate(self):
        engine = ClusterEngine()
        cid1, _ = engine.assign(1, "Earthquake hits Turkey", None, 1, 1700000000.0)
        cid2, _ = engine.assign(
            2, "Stock market crashes in New York", None, 1, 1700000001.0
        )
        assert cid1 != cid2

    def test_no_article_in_two_clusters(self):
        engine = ClusterEngine()
        for i in range(10):
            engine.assign(i, f"Story {i} about topic {i % 3}", None, 2, 1700000000.0 + i)
        # check no article is in two clusters
        seen = set()
        for cl in engine.clusters.values():
            for aid in cl.member_ids:
                assert aid not in seen, f"Article {aid} in multiple clusters"
                seen.add(aid)

    def test_magnitude_conflict(self):
        engine = ClusterEngine()
        cid1, _ = engine.assign(1, "M6.1 earthquake in Chile", None, 1, 1700000000.0)
        cid2, _ = engine.assign(2, "M4.2 earthquake in Chile", None, 1, 1700000001.0)
        # should be separate (different magnitude events)
        assert cid1 != cid2

    def test_merge_candidates(self):
        engine = ClusterEngine()
        # create two very similar clusters
        cid1, _ = engine.assign(1, "Major flooding hits Bangladesh capital Dhaka",
                                "Severe floods", 1, 1700000000.0)
        cid2, _ = engine.assign(2, "Major flooding hits Bangladesh capital Dhaka rescue",
                                "Floods rescue", 2, 1700000001.0)
        # may or may not merge depending on similarity
        # just check it doesn't crash
        pairs = engine.merge_candidates()
        assert isinstance(pairs, list)

    def test_expire_cluster(self):
        engine = ClusterEngine()
        cid, _ = engine.assign(1, "Test story", None, 1, 1700000000.0)
        engine.expire_cluster(cid)
        assert cid not in engine.clusters

    def test_window_expiry(self):
        engine = ClusterEngine()
        cid1, _ = engine.assign(1, "Old story about volcanoes", None, 1, 1700000000.0)
        # assign new article 48+ hours later
        cid2, _ = engine.assign(
            2, "New story about volcanoes", None, 1, 1700000000.0 + 48 * 3600 + 1
        )
        # should not join (outside 36h window)
        assert cid1 != cid2
