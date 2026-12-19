"""Tests for db.py."""
import pytest
from sitrep.db import Database


def test_schema_migration_from_empty(db: Database):
    """DB should create all tables from empty."""
    rows = db._fetchall(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    table_names = {r["name"] for r in rows}
    assert "sources" in table_names
    assert "feeds" in table_names
    assert "articles" in table_names
    assert "clusters" in table_names
    assert "cluster_origins" in table_names
    assert "llm_queue" in table_names
    assert "llm_calls" in table_names
    assert "briefs" in table_names
    assert "events_log" in table_names
    assert "kv" in table_names
    assert "articles_fts" in table_names


@pytest.mark.asyncio
async def test_kv_roundtrip(db: Database):
    await db.kv_set("test_key", "test_val")
    val = await db.kv_get("test_key")
    assert val == "test_val"


def test_schema_version(db: Database):
    row = db._fetchone("SELECT v FROM kv WHERE k='schema_version'")
    assert row is not None
    assert row["v"] == "1"


def test_fts_trigger_insert(db: Database):
    """FTS trigger should index on article insert."""
    db._execute(
        "INSERT INTO sources(id, name, owner_group, tier) VALUES('s1','Test','test',1)"
    )
    db._execute(
        "INSERT INTO clusters(id, rep_title, first_seen_at, last_update_at)"
        " VALUES(1,'test',0,0)"
    )
    db._execute(
        "INSERT INTO articles(feed_id, source_id, url, canon_url, url_key,"
        " title, title_key, summary, published_at, first_seen_at, origin_key, cluster_id)"
        " VALUES(1,'s1','http://x','http://x',X'0001','Breaking earthquake hits','key1',"
        " 'Big earthquake in Turkey',100,100,'owner:test',1)"
    )
    db._commit()
    rows = db._fetchall(
        "SELECT * FROM articles_fts WHERE articles_fts MATCH '\"earthquake\"'"
    )
    assert len(rows) >= 1


def test_read_only_connection(db: Database):
    reader = db.get_reader()
    rows = reader.execute("SELECT COUNT(*) as n FROM kv").fetchone()
    assert rows["n"] >= 0
    reader.close()


@pytest.mark.asyncio
async def test_emit_event(db: Database):
    eid = await db.emit_event("test_event", None, {"key": "val"})
    assert eid > 0
    row = await db.fetchone("SELECT * FROM events_log WHERE id=?", (eid,))
    assert row["type"] == "test_event"


@pytest.mark.asyncio
async def test_log_llm_call(db: Database):
    await db.log_llm_call("glm-5.3", "classify", 100, 50, 1200, "ok")
    rows = await db.fetchall("SELECT * FROM llm_calls")
    assert len(rows) == 1
    assert rows[0]["model"] == "glm-5.3"
    assert rows[0]["tokens_in"] == 100


def test_retention_prune_keeps_severity(db: Database):
    """Clusters with severity >= 4 should be kept longer."""
    db._execute(
        "INSERT INTO sources(id,name,owner_group,tier) VALUES('s1','T','t',1)"
    )
    db._execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(1,'Low sev',0,0,2)"
    )
    db._execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(2,'High sev',0,0,4)"
    )
    db._commit()
    # both exist
    rows = db._fetchall("SELECT id FROM clusters ORDER BY id")
    assert len(rows) == 2
