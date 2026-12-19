"""Tests for api.py and app.py endpoints via TestClient."""
import json
import pytest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from sitrep.api import router
from sitrep.app import SSEHub
from sitrep.config import Config
from sitrep.db import Database


@pytest.fixture
def app_client(config: Config, db: Database):
    """Create a test client with pre-initialized DB, NO real lifespan."""
    @asynccontextmanager
    async def _noop_lifespan(app):
        yield

    app = FastAPI(title="SITREP-test", lifespan=_noop_lifespan)

    @app.middleware("http")
    async def csp_header(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self'; img-src 'self' data:"
        )
        return response

    app.include_router(router)
    app.state.db = db
    app.state.sse = SSEHub()
    app.state.start_time = 1_700_000_000
    app.state.config = config
    with TestClient(app) as client:
        yield client


@pytest.fixture
def seeded_db(db: Database):
    """Seed DB with sample data for API tests."""
    db._execute(
        "INSERT INTO sources(id,name,owner_group,tier,region,state_affiliated,class)"
        " VALUES('reuters','Reuters','reuters',1,'NA',0,'news')"
    )
    db._execute(
        "INSERT INTO sources(id,name,owner_group,tier,region,state_affiliated,class)"
        " VALUES('rt','RT','rt',2,'RU-CIS',1,'news')"
    )
    db._execute(
        "INSERT INTO feeds(id,source_id,url,kind,state,enabled,interval_s,last_ok_at)"
        " VALUES(1,'reuters','http://feeds.reuters.com/rss','rss','active',1,180,1700000000)"
    )
    db._execute(
        "INSERT INTO feeds(id,source_id,url,kind,state,enabled,interval_s)"
        " VALUES(2,'rt','http://rt.com/rss','rss','dormant',1,600)"
    )
    # clusters
    db._execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,member_count,"
        "independent_count,severity,confirm_label,rank,hidden,region,category)"
        " VALUES(1,'Earthquake in Turkey',1700000000,1700001000,5,3,3,'CONFIRMED',8.5,0,'MENA','disaster_natural')"
    )
    db._execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,member_count,"
        "independent_count,severity,confirm_label,rank,hidden,region,category,x_count)"
        " VALUES(2,'X only post',1700000000,1700001000,2,2,2,'X_ONLY',2.0,0,'NA','other',2)"
    )
    db._execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,member_count,"
        "independent_count,severity,confirm_label,rank,hidden)"
        " VALUES(3,'Hidden cluster',1700000000,1700001000,1,1,1,'SINGLE_SOURCE',1.0,1)"
    )
    db._execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,member_count,"
        "independent_count,severity,confirm_label,rank,hidden,is_alert)"
        " VALUES(4,'M7.2 Earthquake',1700000000,1700001000,1,1,4,'OFFICIAL',10.0,0,1)"
    )
    # articles
    db._execute(
        "INSERT INTO articles(id,feed_id,source_id,url,canon_url,url_key,"
        "title,title_key,summary,published_at,first_seen_at,origin_key,cluster_id)"
        " VALUES(1,1,'reuters','http://r.com/1','http://r.com/1',X'0001',"
        "'Earthquake hits Turkey','key1','Large quake',1700000000,1700000000,'owner:reuters',1)"
    )
    db._execute(
        "INSERT INTO articles(id,feed_id,source_id,url,canon_url,url_key,"
        "title,title_key,summary,published_at,first_seen_at,origin_key,cluster_id,alert_json)"
        " VALUES(2,1,'reuters','http://r.com/2','http://r.com/2',X'0002',"
        "'M7.2 Earthquake','key2',NULL,1700000000,1700000000,'owner:reuters',4,"
        "'{\"type\":\"quake\",\"title\":\"M7.2 Earthquake\",\"severity\":4}')"
    )
    # briefs
    db._execute(
        "INSERT INTO briefs(id,created_at,model,headline,body_json)"
        " VALUES(1,1700000000,'glm-5.3','All quiet',"
        "'{\"bullets\":[{\"cid\":1,\"text\":\"Quake update\",\"status\":\"stable\"}],"
        "\"watch\":[\"Storm\"],\"caveats\":null}')"
    )
    # llm_calls
    db._execute(
        "INSERT INTO llm_calls(id,at,model,purpose,tokens_in,tokens_out,latency_ms,status)"
        " VALUES(1,1700000000,'glm-5.3','classify',500,100,1200,'ok')"
    )
    db._commit()
    return db


class TestClusters:
    def test_list_clusters(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters")
        assert resp.status_code == 200
        data = resp.json()
        assert "items" in data
        assert "next_cursor" in data
        # hidden cluster 3 excluded, cluster 4 (alert) included
        ids = {c["id"] for c in data["items"]}
        assert 3 not in ids  # hidden
        assert 1 in ids

    def test_filter_by_region(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters?region=MENA")
        data = resp.json()
        for item in data["items"]:
            assert item["region"] == "MENA"

    def test_filter_by_category(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters?category=disaster_natural")
        data = resp.json()
        assert len(data["items"]) >= 1

    def test_filter_min_sev(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters?min_sev=3")
        data = resp.json()
        for item in data["items"]:
            assert item["severity"] >= 3

    def test_hide_state(self, app_client, seeded_db):
        # Add a STATE_MEDIA_ONLY cluster
        seeded_db._execute(
            "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,"
            "severity,confirm_label,rank,hidden)"
            " VALUES(5,'State news',1700000000,1700001000,2,'STATE_MEDIA_ONLY',1.5,0)"
        )
        seeded_db._commit()
        resp = app_client.get("/api/clusters?hide_state=1")
        data = resp.json()
        for item in data["items"]:
            assert item["label"] != "STATE_MEDIA_ONLY"

    def test_hide_x(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters?hide_x=1")
        data = resp.json()
        for item in data["items"]:
            assert item["label"] != "X_ONLY"

    def test_keyset_pagination(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters?limit=1")
        data = resp.json()
        assert len(data["items"]) == 1
        cursor = data["next_cursor"]
        assert cursor is not None
        resp2 = app_client.get(f"/api/clusters?cursor={cursor}&limit=1")
        data2 = resp2.json()
        assert len(data2["items"]) >= 1
        # different cluster
        assert data2["items"][0]["id"] != data["items"][0]["id"]

    def test_get_cluster_detail(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters/1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == 1
        assert "members" in data
        assert len(data["members"]) >= 1

    def test_get_cluster_404(self, app_client, seeded_db):
        resp = app_client.get("/api/clusters/9999")
        assert resp.status_code == 404


class TestTicker:
    def test_ticker(self, app_client, seeded_db):
        resp = app_client.get("/api/ticker")
        assert resp.status_code == 200
        data = resp.json()
        assert "items" in data
        # only severity>=3 or CONFIRMED
        for item in data["items"]:
            assert item["severity"] >= 3 or item["label"] == "CONFIRMED"


class TestSearch:
    def test_empty_query(self, app_client, seeded_db):
        resp = app_client.get("/api/search?q=")
        data = resp.json()
        assert data["items"] == []

    def test_fts_search(self, app_client, seeded_db):
        resp = app_client.get("/api/search?q=earthquake")
        data = resp.json()
        assert len(data["items"]) >= 1
        # items should have snippet field
        assert "snippet" in data["items"][0]


class TestAlerts:
    def test_alerts_list(self, app_client, seeded_db):
        resp = app_client.get("/api/alerts")
        data = resp.json()
        assert "items" in data
        assert len(data["items"]) >= 1

    def test_alerts_filter_type(self, app_client, seeded_db):
        resp = app_client.get("/api/alerts?type=quake")
        data = resp.json()
        assert len(data["items"]) >= 1
        for item in data["items"]:
            assert item["type"] == "quake"


class TestBrief:
    def test_brief(self, app_client, seeded_db):
        resp = app_client.get("/api/brief")
        data = resp.json()
        assert data["headline"] == "All quiet"
        assert len(data["bullets"]) >= 1

    def test_brief_empty(self, app_client, db):
        resp = app_client.get("/api/brief")
        data = resp.json()
        assert data is None


class TestSources:
    def test_list_sources(self, app_client, seeded_db):
        resp = app_client.get("/api/sources")
        data = resp.json()
        assert "items" in data
        assert len(data["items"]) >= 2
        # check fields exist
        item = data["items"][0]
        assert "feed_id" in item
        assert "name" in item
        assert "tier" in item

    def test_source_history(self, app_client, seeded_db):
        resp = app_client.get("/api/sources/1/history")
        data = resp.json()
        assert "items" in data


class TestFeedOps:
    def test_force_poll(self, app_client, seeded_db):
        resp = app_client.post("/api/feeds/1/poll")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_patch_feed(self, app_client, seeded_db):
        resp = app_client.patch(
            "/api/feeds/1",
            json={"enabled": False, "interval_s": 999},
        )
        assert resp.status_code == 200


class TestClusterOps:
    def test_hide_cluster(self, app_client, seeded_db):
        resp = app_client.post("/api/clusters/1/hide")
        assert resp.status_code == 200
        # verify hidden
        resp2 = app_client.get("/api/clusters")
        ids = {c["id"] for c in resp2.json()["items"]}
        assert 1 not in ids

    def test_detach_article(self, app_client, seeded_db):
        resp = app_client.post(
            "/api/clusters/1/detach",
            json={"article_id": 1},
        )
        assert resp.status_code == 200


class TestStatus:
    def test_status(self, app_client, seeded_db):
        resp = app_client.get("/api/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "feeds_ok" in data
        assert "feeds_total" in data
        assert "llm_state" in data
        assert "version" in data
        assert data["version"] == "0.1.0"

    def test_healthz(self, app_client, seeded_db):
        resp = app_client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


class TestCSP:
    def test_csp_header(self, app_client, seeded_db):
        resp = app_client.get("/healthz")
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp


class TestSSEHub:
    def test_add_remove_client(self):
        hub = SSEHub()
        cid, q = hub.add_client()
        assert cid in hub._clients
        hub.remove_client(cid)
        assert cid not in hub._clients

    @pytest.mark.asyncio
    async def test_broadcast(self):
        hub = SSEHub()
        cid, q = hub.add_client()
        await hub.broadcast("test", {"key": "val"}, event_id=1)
        ev = q.get_nowait()
        assert ev["type"] == "test"
        assert ev["data"]["key"] == "val"
        hub.remove_client(cid)

    @pytest.mark.asyncio
    async def test_coalesce(self):
        hub = SSEHub()
        cid, q = hub.add_client()
        await hub.broadcast("cluster_update", {"id": 1}, cluster_id=1)
        # second broadcast within 3s should be coalesced
        await hub.broadcast("cluster_update", {"id": 1}, cluster_id=1)
        assert q.qsize() == 1  # only first went through
        hub.remove_client(cid)

    def test_replay(self):
        hub = SSEHub()
        # manually append events
        hub._last_events = [
            {"type": "t", "data": {}, "id": 1},
            {"type": "t", "data": {}, "id": 2},
            {"type": "t", "data": {}, "id": 3},
        ]
        replayed = hub.replay_since(1)
        assert len(replayed) == 2
        assert replayed[0]["id"] == 2
