"""Tests for risk-keyword counting used by the X-only severity cap (A3)."""
from sitrep.severity import count_risk_keywords


def test_counts_distinct_risk_keywords():
    assert count_risk_keywords("Explosion and missile strike kills 12") >= 3
    assert count_risk_keywords("Explosion reported") == 1
    assert count_risk_keywords("Explosion explosion explosion") == 1


def test_no_keywords():
    assert count_risk_keywords("Local bakery wins regional award") == 0
    assert count_risk_keywords("") == 0
    assert count_risk_keywords(None) == 0


def test_extreme_keyword_detected():
    assert count_risk_keywords("Nuclear plant evacuation ordered") == 2
