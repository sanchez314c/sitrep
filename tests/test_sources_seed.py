"""Tests for sources_seed.py."""
import json
from pathlib import Path

import pytest

from sitrep.db import Database
from sitrep.sources_seed import (
    X_HANDLES, build_sources, classify_kind, derive_owner_group,
    derive_source_id, interval_for_feed, load_sources_into_db,
    map_region, save_sources_json,
)


class TestRegionMap:
    def test_europe(self):
        assert map_region("europe", "GB") == "EU"

    def test_asia_pacific_japan(self):
        assert map_region("asia_pacific", "JP") == "EASIA"

    def test_asia_pacific_india(self):
        assert map_region("asia_pacific", "IN") == "SASIA"

    def test_asia_pacific_thailand(self):
        assert map_region("asia_pacific", "TH") == "SEASIA"

    def test_asia_pacific_australia(self):
        assert map_region("asia_pacific", "AU") == "OCEANIA"

    def test_asia_pacific_fallback(self):
        assert map_region("asia_pacific", "XX") == "EASIA"

    def test_unknown_region(self):
        assert map_region("unknown", "XX") == "GLOBAL"


class TestOwnerGroup:
    def test_bbc(self):
        assert derive_owner_group("BBC News", "https://feeds.bbci.co.uk/news/rss.xml") == "bbc"

    def test_reuters(self):
        assert derive_owner_group("Reuters World", "https://feeds.reuters.com/rss") == "reuters"

    def test_fallback_domain(self):
        assert derive_owner_group("Obscure Feed", "https://obscure.example.com/rss") == "example"


class TestSourceID:
    def test_simple(self):
        assert derive_source_id("BBC News", "x") == "bbc_news"

    def test_long_name(self):
        sid = derive_source_id("A" * 100, "x")
        assert len(sid) <= 60


class TestClassifyKind:
    def test_rss(self):
        assert classify_kind({"format": "rss", "url": "https://bbc.co.uk/rss"}) == "rss"

    def test_json_alert(self):
        assert classify_kind({
            "format": "geojson", "category": "hazard",
            "url": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson",
        }) == "json_alert"

    def test_atom(self):
        assert classify_kind({"format": "atom", "url": "https://example.com/atom"}) == "atom"


class TestIntervals:
    def test_usgs(self):
        result = interval_for_feed({"url": "https://earthquake.usgs.gov/feed"}, 1)
        assert result["min_s"] == 60
        assert result["max_s"] == 300

    def test_tier_based(self):
        result = interval_for_feed({"url": "https://example.com/rss"}, 2)
        assert result["min_s"] == 180
        assert result["max_s"] == 1200


class TestBuildSources:
    def test_with_fixture_feeds(self, tmp_path):
        research = tmp_path / "research"
        research.mkdir()
        feeds = [
            {
                "name": "Test Feed A",
                "url": "https://example.com/feed_a",
                "region": "europe",
                "country": "GB",
                "tier": 2,
                "state_media": False,
                "lang": "en",
            },
            {
                "name": "Test Feed B",
                "url": "https://example.com/feed_b",
                "region": "asia_pacific",
                "country": "JP",
                "tier": 3,
                "state_media": False,
            },
        ]
        (research / "feeds_test.json").write_text(json.dumps(feeds))
        sources = build_sources(research)
        # should have feeds + X_HANDLES + GDELT
        assert len(sources) >= 2 + len(X_HANDLES) + 8

    def test_dedup_urls(self, tmp_path):
        research = tmp_path / "research"
        research.mkdir()
        feeds = [
            {"name": "A", "url": "https://dup.com/rss", "tier": 1},
            {"name": "B", "url": "https://dup.com/rss", "tier": 2},  # dupe
        ]
        (research / "feeds_dup.json").write_text(json.dumps(feeds))
        sources = build_sources(research)
        urls = [s["url"] for s in sources if "dup.com" in s["url"]]
        assert len(urls) == 1

    def test_x_handles_included(self, tmp_path):
        research = tmp_path / "research"
        research.mkdir()
        sources = build_sources(research)
        x_sources = [s for s in sources if s["id"].startswith("x:")]
        assert len(x_sources) == len(X_HANDLES)

    def test_gdelt_lanes_included(self, tmp_path):
        research = tmp_path / "research"
        research.mkdir()
        sources = build_sources(research)
        gdelt = [s for s in sources if s["id"].startswith("gdelt:")]
        assert len(gdelt) == 8


class TestLoadIntoDB:
    def test_load(self, tmp_path, db):
        research = tmp_path / "research"
        research.mkdir()
        feeds = [
            {"name": "Test", "url": "https://example.com/rss", "tier": 2,
             "region": "europe", "country": "GB"},
        ]
        (research / "feeds_test.json").write_text(json.dumps(feeds))
        sources = build_sources(research)
        save_sources_json(sources, tmp_path / "data" / "sources.json")
        load_sources_into_db(sources, db)
        rows = db._fetchall("SELECT * FROM sources")
        assert len(rows) >= 1
        feed_rows = db._fetchall("SELECT * FROM feeds")
        assert len(feed_rows) >= 1
