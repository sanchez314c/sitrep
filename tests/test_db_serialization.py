"""Regression tests for the single-owner-thread DB.

Live run produced 'bad parameter or other API misuse' because one sqlite3
connection was used from several executor threads at once.
"""
import asyncio

import pytest

from sitrep.db import Database


@pytest.mark.asyncio
async def test_concurrent_reads_and_writes_are_serialized(db: Database):
    """Many coroutines reading and writing at once must not corrupt the conn."""
    async def writer(n: int) -> None:
        for i in range(25):
            await db.execute(
                "INSERT INTO clusters(rep_title, first_seen_at, last_update_at)"
                " VALUES(?,?,?)",
                (f"c{n}-{i}", 0, 0),
            )

    async def reader() -> None:
        for _ in range(25):
            await db.fetchall("SELECT id FROM clusters")
            await db.fetchone("SELECT COUNT(*) AS n FROM clusters")

    await asyncio.gather(*[writer(n) for n in range(8)], *[reader() for _ in range(8)])

    row = await db.fetchone("SELECT COUNT(*) AS n FROM clusters")
    assert row["n"] == 200


@pytest.mark.asyncio
async def test_sync_helpers_work_alongside_async_calls(db: Database):
    await db.execute("INSERT INTO kv(k,v) VALUES('a','1')")
    assert db._fetchone("SELECT v FROM kv WHERE k='a'")["v"] == "1"
    db._execute("INSERT INTO kv(k,v) VALUES('b','2')")
    rows = await db.fetchall("SELECT k FROM kv WHERE k IN ('a','b') ORDER BY k")
    assert [r["k"] for r in rows] == ["a", "b"]


@pytest.mark.asyncio
async def test_insert_ignoring_returns_none_on_conflict(db: Database):
    """A skipped insert must never return the previous insert's rowid."""
    sql = (
        "INSERT OR IGNORE INTO articles(feed_id, source_id, url, canon_url, url_key,"
        " title, title_key, summary, published_at, first_seen_at, origin_key)"
        " VALUES(1,'s1','http://a','http://a',X'0001','t',X'01',NULL,1,1,'owner:t')"
    )
    first = await db.insert_ignoring(sql)
    second = await db.insert_ignoring(sql)

    # a later successful insert must not change the answer for a duplicate
    other = sql.replace("X'0001'", "X'0002'").replace("http://a", "http://b")
    third = await db.insert_ignoring(other)
    fourth = await db.insert_ignoring(sql)

    assert first == 1
    assert second is None
    assert third == 2
    assert fourth is None


@pytest.mark.asyncio
async def test_run_is_atomic_read_modify_write(db: Database):
    await db.execute("INSERT INTO kv(k,v) VALUES('counter','0')")
    await db.commit()

    def bump(conn):
        cur = conn.execute("SELECT v FROM kv WHERE k='counter'").fetchone()
        nxt = str(int(cur["v"]) + 1)
        conn.execute("UPDATE kv SET v=? WHERE k='counter'", (nxt,))
        return nxt

    results = await asyncio.gather(*[db.run(bump) for _ in range(50)])
    assert results[-1] == "50"
    row = await db.fetchone("SELECT v FROM kv WHERE k='counter'")
    assert row["v"] == "50"
