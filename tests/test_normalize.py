"""Tests for normalize.py."""
import pytest
from sitrep.normalize import (
    canonical_url, clean_summary, clean_title, detect_wire_credit,
    norm_title_for_key, normalize_item, parse_published, title_key, url_key,
)


class TestCanonicalURL:
    def test_strip_utm(self):
        assert canonical_url(
            "https://example.com/article?utm_source=rss&utm_medium=feed&id=123"
        ) == "https://example.com/article?id=123"

    def test_strip_fbclid(self):
        assert canonical_url(
            "https://example.com/page?fbclid=abc123"
        ) == "https://example.com/page"

    def test_strip_www(self):
        assert canonical_url("https://www.bbc.com/news") == "https://bbc.com/news"

    def test_strip_m_prefix(self):
        assert canonical_url("https://m.reuters.com/article/1") == "https://reuters.com/article/1"

    def test_strip_amp_prefix(self):
        assert canonical_url("https://amp.cnn.com/cnn/2024") == "https://cnn.com/cnn/2024"

    def test_strip_fragment(self):
        assert canonical_url("https://example.com/page#section") == "https://example.com/page"

    def test_sort_params(self):
        result = canonical_url("https://example.com/?z=1&a=2")
        assert "a=2" in result
        assert result.index("a=2") < result.index("z=1")

    def test_strip_trailing_slash(self):
        assert canonical_url("https://example.com/page/") == "https://example.com/page"

    def test_keep_root_slash(self):
        assert canonical_url("https://example.com/") == "https://example.com/"

    def test_strip_amp_suffix(self):
        assert canonical_url("https://example.com/article/amp") == "https://example.com/article"

    def test_strip_amp_param(self):
        assert canonical_url("https://example.com/page?amp=1&id=5") == "https://example.com/page?id=5"

    def test_collapse_double_slashes(self):
        assert canonical_url("https://example.com//page//here") == "https://example.com/page/here"

    def test_default_port_stripped(self):
        assert canonical_url("https://example.com:443/page") == "https://example.com/page"
        assert canonical_url("http://example.com:80/page") == "http://example.com/page"

    def test_nondefault_port_kept(self):
        assert "8080" in canonical_url("https://example.com:8080/page")


class TestCleanTitle:
    def test_strip_html(self):
        assert clean_title("<b>Breaking</b> news") == "Breaking news"

    def test_unescape(self):
        assert clean_title("Trump &amp; Biden") == "Trump & Biden"

    def test_strip_suffix_bbc(self):
        result = clean_title("Earthquake hits Turkey - BBC News", "BBC News")
        assert "BBC News" not in result
        assert result == "Earthquake hits Turkey"

    def test_strip_suffix_reuters(self):
        result = clean_title("Oil prices surge | Reuters", "Reuters")
        assert "Reuters" not in result

    def test_nfkc_normalize(self):
        # fullwidth chars
        assert clean_title("ＡＢＣ") == "ABC"


class TestSummary:
    def test_truncate_600(self):
        long = "word " * 200  # 1000 chars
        result = clean_summary(long)
        assert len(result) <= 600

    def test_drop_if_matches_title(self):
        assert clean_summary("Breaking news today", "Breaking news today") is None

    def test_strip_html(self):
        result = clean_summary("<p>Some <b>text</b></p>")
        assert "<" not in result


class TestDateParsing:
    def test_missing_uses_now(self):
        epoch, backfill = parse_published(None, None, 1700000000.0)
        assert epoch == 1700000000
        assert backfill is False

    def test_future_clamped(self):
        # 1 hour in the future
        future = (2024, 1, 1, 12, 0, 0, 0, 0, 0)
        epoch, _ = parse_published(future, None, 1700000000.0)
        # either clamped or used as-is depending on offset
        assert epoch <= 1700000600  # clamped to now + 10min

    def test_old_marked_backfill(self):
        old = (2023, 1, 1, 0, 0, 0, 0, 0, 0)
        epoch, backfill = parse_published(old, None, 1700000000.0)
        assert backfill is True


class TestWireCredit:
    def test_detect_ap(self):
        assert detect_wire_credit("Attack in Kabul (AP)", None) == "ap"

    def test_detect_reuters(self):
        assert detect_wire_credit("Oil surges", "By Reuters staff") == "reuters"

    def test_detect_afp(self):
        assert detect_wire_credit("Floods hit Bangladesh (AFP)", None) == "afp"

    def test_no_wire(self):
        assert detect_wire_credit("Local fire downtown", "small fire") is None


class TestNormalizeItem:
    def test_basic_item(self):
        entry = {
            "link": "https://www.example.com/article?utm_source=rss",
            "title": "Breaking: Earthquake hits <b>Turkey</b> - Example News",
            "summary": "A large earthquake hit Turkey today.",
            "published_parsed": (2024, 1, 15, 10, 0, 0, 0, 15, 0),
        }
        result = normalize_item(
            entry, "example", "Example News", "example", False, False, 1,
            1705312000.0,
        )
        assert result is not None
        assert "utm_source" not in result["canon_url"]
        assert "<b>" not in result["title"]
        assert "Example News" not in result["title"]

    def test_missing_link_uses_guid(self):
        entry = {
            "id": "https://example.com/guid/123",
            "title": "Some news",
        }
        result = normalize_item(entry, "s1", "S1", "s1", False, False, 1, 1700000000.0)
        assert result is not None
        assert result["url"] == "https://example.com/guid/123"

    def test_no_url_returns_none(self):
        result = normalize_item(
            {"title": "News"}, "s1", "S1", "s1", False, False, 1, 1700000000.0
        )
        assert result is None

    def test_no_title_returns_none(self):
        result = normalize_item(
            {"link": "https://example.com", "title": ""},
            "s1", "S1", "s1", False, False, 1, 1700000000.0,
        )
        assert result is None
