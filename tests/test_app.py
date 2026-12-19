"""Tests for app.py ingest functions and SSE formatting."""
import json
import pytest

from sitrep.app import (
    SSEHub, _format_sse, ingest_items, ingest_alerts, ingest_x_posts,
)
from sitrep.clock import FakeClock, WallClock
from sitrep.cluster import ClusterEngine
from sitrep.config import Config
from sitrep.db import Database
from sitrep.normalize import canonical_url, url_key, title_key


class TestFormatSSE:
    def test_basic(self):
        ev = {"type": "test", "data": {"key": "val"}, "id": 1}
        result = _format_sse(ev)
        assert "event: test" in result
        assert '"key": "val"' in result or '"key":"val"' in result
        assert "id: 1" in result
        assert result.endswith("\n\n")

    def test_no_id(self):
        ev = {"type": "ping", "data": {}, "id": None}
        result = _format_sse(ev)
        assert "id:" not in result
        assert "event: ping" in result


class TestIngestItems:
    @pytest.mark.asyncio
    async def test_ingest_new_article(self, db, fake_clock):
        # setup source
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier,region,state_affiliated,class)"
            " VALUES('reuters','Reuters','reuters',1,'NA',0,'news')"
        )
        await db.commit()

        engine = ClusterEngine()
        sse = SSEHub()
        clock = fake_clock

        canon = canonical_url("https://reuters.com/article/1")
        item = {
            "feed_id": 1,
            "source_id": "reuters",
            "url": "https://reuters.com/article/1",
            "canon_url": canon,
            "url_key": url_key(canon),
            "title": "Major earthquake hits Turkey",
            "title_key": title_key("Major earthquake hits Turkey"),
            "summary": "A large earthquake hit Turkey today.",
            "published_at": int(fake_clock.now()),
            "first_seen_at": int(fake_clock.now()),
            "wire_origin": None,
            "origin_key": "owner:reuters",
            "backfill": 0,
        }

        feed = {"id": 1, "source_id": "reuters"}
        await ingest_items(feed, [item], db, engine, clock, sse)

        # check article created
        rows = await db.fetchall("SELECT * FROM articles WHERE source_id='reuters'")
        assert len(rows) == 1

        # check cluster created
        clusters = await db.fetchall("SELECT * FROM clusters")
        assert len(clusters) >= 1

    @pytest.mark.asyncio
    async def test_dedup_by_url_key(self, db, fake_clock):
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier,region,state_affiliated,class)"
            " VALUES('reuters','Reuters','reuters',1,'NA',0,'news')"
        )
        await db.commit()

        engine = ClusterEngine()
        sse = SSEHub()

        canon = canonical_url("https://reuters.com/dup")
        item = {
            "feed_id": 1, "source_id": "reuters",
            "url": "https://reuters.com/dup", "canon_url": canon,
            "url_key": url_key(canon),
            "title": "Duplicate article",
            "title_key": title_key("Duplicate article"),
            "summary": None,
            "published_at": int(fake_clock.now()),
            "first_seen_at": int(fake_clock.now()),
            "wire_origin": None, "origin_key": "owner:reuters", "backfill": 0,
        }

        await ingest_items({"id": 1, "source_id": "reuters"}, [item], db, engine, fake_clock, sse)
        await ingest_items({"id": 1, "source_id": "reuters"}, [item], db, engine, fake_clock, sse)

        rows = await db.fetchall("SELECT * FROM articles WHERE source_id='reuters'")
        assert len(rows) == 1  # second was deduped


class TestIngestAlerts:
    @pytest.mark.asyncio
    async def test_ingest_alert(self, db, fake_clock):
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier,region,state_affiliated,class)"
            " VALUES('usgs','USGS','usgs',1,'NA',0,'primary_alert')"
        )
        await db.commit()

        sse = SSEHub()
        feed = {"id": 1, "source_id": "usgs"}
        events = [{
            "alert_id": "us2024abcd",
            "type": "quake",
            "title": "M7.0 Earthquake in Turkey",
            "severity": 4,
            "url": "https://usgs.gov/event/1",
            "at": int(fake_clock.now()),
        }]

        await ingest_alerts(feed, events, db, fake_clock, sse)

        articles = await db.fetchall("SELECT * FROM articles")
        assert len(articles) >= 1
        clusters = await db.fetchall("SELECT * FROM clusters WHERE is_alert=1")
        assert len(clusters) >= 1


class TestIngestXPosts:
    @pytest.mark.asyncio
    async def test_ingest_post(self, db, fake_clock):
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier,region,state_affiliated,class)"
            " VALUES('x:reuters','X: @Reuters','reuters',1,'GLOBAL',0,'x_official')"
        )
        await db.commit()

        engine = ClusterEngine()
        sse = SSEHub()
        posts = [{
            "tweet_id": "17000001",
            "handle": "Reuters",
            "text": "BREAKING: Major earthquake in Turkey",
        }]

        await ingest_x_posts("Reuters", posts, db, engine, fake_clock, sse)

        articles = await db.fetchall("SELECT * FROM articles WHERE source_id='x:reuters'")
        assert len(articles) >= 1
