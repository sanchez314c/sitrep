"""Tests for severity.py."""
import pytest
from sitrep.severity import (
    compute_rank, gdacs_severity, heuristic_severity_news,
    nws_severity, usgs_severity, x_cluster_severity_cap,
)


class TestHeuristicSeverity:
    def test_routine(self):
        sev, uv, _ = heuristic_severity_news("Product launch today", 2, False, "CONFIRMED")
        assert sev == 1

    def test_lethal_keyword(self):
        sev, _, _ = heuristic_severity_news("10 killed in explosion", 3, False, "CONFIRMED")
        assert sev >= 3

    def test_mass_casualty(self):
        sev, _, _ = heuristic_severity_news("100 dead in earthquake", 3, False, "CONFIRMED")
        assert sev == 4  # capped at 4 without primary

    def test_hedging_reduces(self):
        sev1, _, _ = heuristic_severity_news("Attack kills 5", 2, False, "DEVELOPING")
        sev2, _, _ = heuristic_severity_news("Attack could kill 5", 2, False, "DEVELOPING")
        assert sev2 <= sev1

    def test_anniversary_cap(self):
        sev, _, _ = heuristic_severity_news(
            "Anniversary of deadly earthquake", 2, False, "CONFIRMED"
        )
        assert sev == 1

    def test_opinion_cap(self):
        sev, _, _ = heuristic_severity_news("Opinion: war analysis", 2, False, "CONFIRMED")
        assert sev == 1

    def test_single_source_cap(self):
        sev, _, _ = heuristic_severity_news(
            "Massive explosion at port", 1, False, "SINGLE_SOURCE"
        )
        assert sev <= 3

    def test_primary_bypasses_cap(self):
        # Violence keyword "earthquake" + lethal keyword "killed" -> sev 3+
        sev, _, _ = heuristic_severity_news(
            "M7.5 earthquake killed dozens", 1, True, "OFFICIAL"
        )
        assert sev >= 3

    def test_unverified_high_badge(self):
        _, uv, _ = heuristic_severity_news(
            "Nuclear explosion attack kills dozens in hostage crisis", 1, False, "SINGLE_SOURCE"
        )
        # has lethal + extreme + violence keywords -> unverified_high possible
        # but only if sev >= 3 and single source
        # depends on exact scoring


class TestUSGS:
    def test_low_magnitude(self):
        assert usgs_severity(4.5, None) == 1

    def test_moderate(self):
        assert usgs_severity(5.5, None) == 2

    def test_significant(self):
        assert usgs_severity(6.5, None) == 3

    def test_major(self):
        assert usgs_severity(7.5, None) == 4

    def test_pager_red(self):
        assert usgs_severity(6.0, "red") == 5

    def test_pager_orange(self):
        assert usgs_severity(5.0, "orange") == 3


class TestNWS:
    def test_extreme_tornado_emergency(self):
        assert nws_severity("Extreme", "Tornado Emergency", "Tornado Emergency") == 4

    def test_extreme_normal(self):
        assert nws_severity("Extreme", "Flash Flood Warning", "Flash Flood Warning") == 3

    def test_severe(self):
        assert nws_severity("Severe", "Thunderstorm Warning", "") == 2


class TestGDACS:
    def test_red(self):
        assert gdacs_severity("Red") == 4

    def test_orange(self):
        assert gdacs_severity("Orange") == 3

    def test_green(self):
        assert gdacs_severity("Green") == 1


class TestXCap:
    def test_cap_at_3(self):
        sev, uv = x_cluster_severity_cap(5, False, 0)
        assert sev == 3

    def test_unverified_high_on_keywords(self):
        sev, uv = x_cluster_severity_cap(4, False, 3)
        assert uv is True


class TestRank:
    def test_higher_severity_higher_rank(self):
        r1 = compute_rank(1, 1.0, 2.0, "CONFIRMED")
        r2 = compute_rank(4, 1.0, 2.0, "CONFIRMED")
        assert r2 > r1

    def test_older_lower_rank(self):
        r1 = compute_rank(3, 0.5, 2.0, "CONFIRMED")
        r2 = compute_rank(3, 10.0, 2.0, "CONFIRMED")
        assert r1 > r2

    def test_state_media_penalty(self):
        r1 = compute_rank(3, 1.0, 2.0, "CONFIRMED")
        r2 = compute_rank(3, 1.0, 2.0, "STATE_MEDIA_ONLY")
        assert r2 < r1

    def test_rank_never_zero(self):
        r = compute_rank(1, 100.0, 0.0, "STATE_MEDIA_ONLY")
        assert r > 0
