"""Tests for fetch/x.py."""
import json
import pytest
from sitrep.fetch.x import XIngester
from sitrep.config import Config
from sitrep.db import Database
from sitrep.clock import FakeClock


class TestXIngester:
    def test_init(self, config, db, fake_clock):
        ingester = XIngester(db, config, fake_clock, client=None, on_posts=None)
        assert ingester._posts_today == 0

    def test_day_reset(self, config, db, fake_clock):
        ingester = XIngester(db, config, fake_clock, client=None, on_posts=None)
        ingester._posts_today = 500
        ingester._day_key = "2023-11-14"
        # advance clock to next day
        fake_clock.set(1_700_200_000.0)
        ingester._check_day_reset()
        assert ingester._posts_today == 0

    @pytest.mark.asyncio
    async def test_resolve_no_client(self, config, db, fake_clock):
        ingester = XIngester(db, config, fake_clock, client=None, on_posts=None)
        await ingester.resolve_user_ids(["Reuters"])
        assert ingester._user_ids == {}

    @pytest.mark.asyncio
    async def test_user_ids_from_kv(self, config, db, fake_clock):
        """Verify the KV store can persist user ID mappings."""
        await db.kv_set("x_user_ids", json.dumps({"Reuters": "12345"}))
        cached = await db.kv_get("x_user_ids")
        ids = json.loads(cached)
        assert ids["Reuters"] == "12345"

    @pytest.mark.asyncio
    async def test_xai_disabled(self, config, db, fake_clock):
        ingester = XIngester(db, config, fake_clock, client=None, on_posts=None)
        # xai_enabled is False by default
        result = await ingester.xai_search("test")
        assert result == []

    @pytest.mark.asyncio
    async def test_poll_no_client(self, config, db, fake_clock):
        ingester = XIngester(db, config, fake_clock, client=None, on_posts=None)
        # should not crash
        await ingester._poll_timeline("Reuters", "12345")
