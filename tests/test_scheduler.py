"""Tests for fetch/scheduler.py."""
import pytest
from unittest.mock import AsyncMock, MagicMock
from sitrep.clock import FakeClock
from sitrep.config import Config
from sitrep.db import Database
from sitrep.fetch.scheduler import Scheduler, _host_key


class TestHostKey:
    def test_simple(self):
        assert _host_key("https://feeds.bbci.co.uk/news/rss.xml") == "co.uk"

    def test_simple_domain(self):
        assert _host_key("https://reuters.com/feed") == "reuters.com"

    def test_subdomain(self):
        assert _host_key("https://rss.nytimes.com/services/xml") == "nytimes.com"


class TestHostGateOverrides:
    def test_reddit_slow_gate(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        gate = scheduler._get_host_gate("https://www.reddit.com/r/news/.rss")
        assert gate.min_gap == 8.0
        assert gate.sem._value == 1

    def test_google_slow_gate(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        gate = scheduler._get_host_gate("https://news.google.com/rss/topics/xyz")
        assert gate.min_gap == 8.0
        assert gate.sem._value == 1

    def test_normal_host_default_gate(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        gate = scheduler._get_host_gate("https://feeds.bbci.co.uk/news/rss.xml")
        assert gate.min_gap == config.per_host_gap_s
        assert gate.sem._value == config.per_host_concurrency


class TestScheduler:
    @pytest.mark.asyncio
    async def test_record_success_shrinks_interval(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        feed = {
            "id": 1, "interval_s": 300, "min_s": 90, "max_s": 600,
            "median_gap_s": None, "consec_fail": 0, "state": "active",
            "source_id": "test",
        }
        # insert feed row
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled)"
            " VALUES(1,'test','http://test','rss',300,90,600,'active',1)"
        )
        await db.commit()

        await scheduler._record_success(feed, new_items=5, latency_ms=100)

        row = await db.fetchone("SELECT * FROM feeds WHERE id=1")
        # interval should have shrunk (300 * 0.7 = 210)
        assert row["interval_s"] < 300
        assert row["consec_fail"] == 0

    @pytest.mark.asyncio
    async def test_record_success_grows_on_no_items(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        feed = {
            "id": 1, "interval_s": 300, "min_s": 90, "max_s": 600,
            "median_gap_s": None, "consec_fail": 0, "state": "active",
        }
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled)"
            " VALUES(1,'test','http://test','rss',300,90,600,'active',1)"
        )
        await db.commit()

        await scheduler._record_success(feed, new_items=0, latency_ms=100)
        row = await db.fetchone("SELECT * FROM feeds WHERE id=1")
        # interval should have grown (300 * 1.25 = 375)
        assert row["interval_s"] > 300

    @pytest.mark.asyncio
    async def test_record_failure_backs_off(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        feed = {
            "id": 1, "interval_s": 300, "min_s": 90, "max_s": 600,
            "median_gap_s": None, "consec_fail": 0, "state": "active",
        }
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled)"
            " VALUES(1,'test','http://test','rss',300,90,600,'active',1)"
        )
        await db.commit()

        await scheduler._record_failure(feed, "500 error")
        row = await db.fetchone("SELECT * FROM feeds WHERE id=1")
        assert row["consec_fail"] == 1
        assert row["last_error"] == "500 error"

    @pytest.mark.asyncio
    async def test_dormant_after_8_failures(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        feed = {
            "id": 1, "interval_s": 300, "min_s": 90, "max_s": 600,
            "median_gap_s": None, "consec_fail": 7, "state": "active",
        }
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled,consec_fail)"
            " VALUES(1,'test','http://test','rss',300,90,600,'active',1,7)"
        )
        await db.commit()

        await scheduler._record_failure(feed, "timeout")
        row = await db.fetchone("SELECT * FROM feeds WHERE id=1")
        assert row["state"] == "dormant"

    @pytest.mark.asyncio
    async def test_retry_after_honored(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        feed = {
            "id": 1, "interval_s": 300, "min_s": 90, "max_s": 600,
            "median_gap_s": None, "consec_fail": 0, "state": "active",
        }
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled)"
            " VALUES(1,'test','http://test','rss',300,90,600,'active',1)"
        )
        await db.commit()

        await scheduler._record_failure(feed, "429", retry_after="120")
        row = await db.fetchone("SELECT * FROM feeds WHERE id=1")
        # next_due should be at least 120s from now
        assert row["next_due_at"] >= int(fake_clock.now()) + 120

    @pytest.mark.asyncio
    async def test_force_poll(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,state,enabled,next_due_at)"
            " VALUES(1,'test','http://test','rss','active',1,99999999)"
        )
        await db.commit()
        await scheduler.force_poll(1)
        row = await db.fetchone("SELECT next_due_at FROM feeds WHERE id=1")
        assert row["next_due_at"] == 0

    @pytest.mark.asyncio
    async def test_health_daily_recorded(self, config, db, fake_clock):
        scheduler = Scheduler(db, config, fake_clock)
        feed = {"id": 1, "interval_s": 300, "min_s": 90, "max_s": 600,
                "median_gap_s": None, "consec_fail": 0, "state": "active"}
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('test','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled)"
            " VALUES(1,'test','http://test','rss',300,90,600,'active',1)"
        )
        await db.commit()
        await scheduler._record_success(feed, new_items=3, latency_ms=200)
        rows = await db.fetchall("SELECT * FROM feed_health_daily WHERE feed_id=1")
        assert len(rows) == 1
        assert rows[0]["items_new"] == 3


class TestAlertEmptyBody:
    """GDELT returns the literal '{}' (or nothing) for an empty window."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [b"{}", b"", b"   ", b"[]"])
    async def test_empty_body_is_not_an_error(self, config, db, fake_clock, body):
        scheduler = Scheduler(db, config, fake_clock)
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier,class)"
            " VALUES('gdelt','GDELT','gdelt',2,'gdelt')"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,state,enabled)"
            " VALUES(500,'gdelt','https://api.gdeltproject.org/api/v2/doc/doc?query=x',"
            "'json_alert',300,600,1200,'active',1)"
        )
        await db.commit()
        feed = dict(db._fetchone("SELECT * FROM feeds WHERE id=500"))

        await scheduler._process_alert(feed, body, 12)

        row = db._fetchone(
            "SELECT consec_fail, last_error, state FROM feeds WHERE id=500"
        )
        assert row["consec_fail"] == 0
        assert row["last_error"] is None
        assert row["state"] == "active"


class TestInFlightDedupe:
    """An overdue feed must not spawn a new task every scheduler tick."""

    @pytest.mark.asyncio
    async def test_overdue_feed_spawned_once(self, config, db, fake_clock):
        import asyncio
        scheduler = Scheduler(db, config, fake_clock)
        await db.execute(
            "INSERT INTO sources(id,name,owner_group,tier) VALUES('t','T','t',1)"
        )
        await db.execute(
            "INSERT INTO feeds(id,source_id,url,kind,interval_s,min_s,max_s,"
            " next_due_at,state,enabled)"
            " VALUES(1,'t','http://t','rss',300,90,600,0,'active',1)"
        )
        await db.commit()

        spawned = []

        async def slow_fetch(feed):
            spawned.append(feed["id"])
            await asyncio.sleep(3)

        scheduler._fetch_feed = slow_fetch
        task = asyncio.create_task(scheduler.run())
        await asyncio.sleep(2.5)
        scheduler._running = False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        assert spawned == [1]
