"""Tests for retention pruning and the cluster merge pass."""
import pytest

from sitrep.cluster import ClusterEngine
from sitrep.maintenance import checkpoint, merge_pass, prune


async def _source(db, sid: str, owner: str = "g"):
    await db.execute(
        "INSERT INTO sources(id,name,owner_group,tier,region,class)"
        " VALUES(?,?,?,1,'NA','news')",
        (sid, sid, owner),
    )


@pytest.mark.asyncio
async def test_prune_keeps_high_severity_articles(db, config, fake_clock):
    now = int(fake_clock.now())
    old = now - 20 * 86400
    await _source(db, "s1", "o1")
    await _source(db, "s2", "o2")
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(1,'low',?,?,2)", (old, old),
    )
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(2,'high',?,?,4)", (now, now),
    )
    await db.execute(
        "INSERT INTO articles(feed_id,source_id,url,canon_url,url_key,title,title_key,"
        " summary,published_at,first_seen_at,origin_key,cluster_id)"
        " VALUES(1,'s1','http://a','http://a',X'01','old low',X'11',NULL,?,?,'owner:o1',1)",
        (old, old),
    )
    await db.execute(
        "INSERT INTO articles(feed_id,source_id,url,canon_url,url_key,title,title_key,"
        " summary,published_at,first_seen_at,origin_key,cluster_id)"
        " VALUES(1,'s2','http://b','http://b',X'02','old high',X'12',NULL,?,?,'owner:o2',2)",
        (old, old),
    )
    await db.commit()

    removed = await prune(db, fake_clock, config)

    assert removed == 1
    titles = [r["title"] for r in await db.fetchall("SELECT title FROM articles")]
    assert titles == ["old high"]
    # the now-empty low cluster is gone, the high one stays
    ids = [r["id"] for r in await db.fetchall("SELECT id FROM clusters")]
    assert ids == [2]


@pytest.mark.asyncio
async def test_merge_pass_mirrors_engine_merge(db, fake_clock):
    engine = ClusterEngine()
    ts = fake_clock.now()
    title = "Earthquake strikes Turkey killing hundreds"
    cid1, new1 = engine.assign(1, title, None, 1, ts)
    # far outside the clustering window -> separate cluster
    cid2, new2 = engine.assign(2, title + " again", None, 2, ts + 500_000)
    assert new1 and new2 and cid1 != cid2

    await _source(db, "s1", "o1")
    await _source(db, "s2", "o2")
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(?,?,?,?,2)", (cid1, title, int(ts), int(ts)),
    )
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(?,?,?,?,2)", (cid2, title, int(ts), int(ts)),
    )
    for i, (sid, owner, cluster) in enumerate(
        [("s1", "o1", cid1), ("s2", "o2", cid2)], start=1
    ):
        await db.execute(
            "INSERT INTO articles(feed_id,source_id,url,canon_url,url_key,title,title_key,"
            " summary,published_at,first_seen_at,origin_key,cluster_id)"
            f" VALUES(1,?,?,?,X'0{i}',?,X'1{i}',NULL,?,?,?,?)",
            (sid, f"http://{i}", f"http://{i}", title, int(ts), int(ts),
             f"owner:{owner}", cluster),
        )
    await db.commit()

    merged = await merge_pass(db, engine, fake_clock, min_score=0.5, window_h=1000)

    assert merged == 1
    absorbed = db._fetchone("SELECT merged_into, hidden FROM clusters WHERE id=?", (cid2,))
    assert absorbed["merged_into"] == cid1
    assert absorbed["hidden"] == 1
    rows = db._fetchall("SELECT cluster_id FROM articles")
    assert all(r["cluster_id"] == cid1 for r in rows)
    member = db._fetchone("SELECT member_count FROM clusters WHERE id=?", (cid1,))
    assert member["member_count"] == 2
    # origins rebuilt and corroboration recomputed from them
    assert db._fetchone("SELECT COUNT(*) AS n FROM cluster_origins WHERE cluster_id=?", (cid1,))["n"] == 2
    assert db._fetchone("SELECT independent_count FROM clusters WHERE id=?", (cid1,))["independent_count"] == 2


@pytest.mark.asyncio
async def test_checkpoint_runs(db, fake_clock):
    await checkpoint(db)  # must not raise
    row = await db.fetchone("PRAGMA wal_checkpoint(TRUNCATE)")
    assert row is not None


@pytest.mark.asyncio
async def test_prune_drops_low_severity_from_llm_queue(db, config, fake_clock):
    now = int(fake_clock.now())
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity,confirm_label)"
        " VALUES(1,'low',?,?,2,'SINGLE_SOURCE')", (now, now),
    )
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity,confirm_label)"
        " VALUES(2,'high',?,?,4,'CONFIRMED')", (now, now),
    )
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity,confirm_label)"
        " VALUES(3,'off',?,?,1,'OFFICIAL')", (now, now),
    )
    for cid in (1, 2, 3):
        await db.execute(
            "INSERT INTO llm_queue(cluster_id,reason,priority,enqueued_at)"
            " VALUES(?,'classify',1,?)", (cid, now),
        )
    await db.commit()

    await prune(db, fake_clock, config)

    left = [r["cluster_id"] for r in await db.fetchall("SELECT cluster_id FROM llm_queue ORDER BY 1")]
    assert left == [2, 3]
