"""Tests for the LLM classify repair retry and alert ingest idempotency."""
import pytest

from sitrep.app import SSEHub, ingest_alerts
from sitrep.llm import FakeLLM, LLMPipeline


@pytest.mark.asyncio
async def test_classify_repairs_invalid_json(db, config, fake_clock):
    bad = {"content": "sorry, I cannot do that", "usage": {"input_tokens": 5, "output_tokens": 5}}
    good = {
        "content": '{"items":[{"cid":7,"category":"conflict","region":"EU",'
                   '"severity":3,"summary":"Short neutral summary"}]}',
        "usage": {"input_tokens": 5, "output_tokens": 5},
    }
    llm = FakeLLM(responses=[bad, good])
    pipeline = LLMPipeline(db, config, llm, fake_clock)

    out = await pipeline.classify_batch([{
        "id": 7, "rep_title": "Shelling reported", "members": [],
        "member_count": 2, "independent_count": 2, "confirm_label": "DEVELOPING",
    }])

    assert [item.cid for item in out] == [7]
    rows = await db.fetchall("SELECT purpose FROM llm_calls ORDER BY id")
    assert rows[-1]["purpose"] == "classify_repair"


@pytest.mark.asyncio
async def test_classify_repair_drops_unknown_cid(db, config, fake_clock):
    bad = {"content": "not json", "usage": {}}
    good = {
        "content": '{"items":[{"cid":999,"severity":4}]}',
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    pipeline = LLMPipeline(db, config, FakeLLM(responses=[bad, good]), fake_clock)

    out = await pipeline.classify_batch([{
        "id": 7, "rep_title": "x", "members": [],
        "member_count": 1, "independent_count": 1, "confirm_label": "SINGLE_SOURCE",
    }])

    assert out == []


@pytest.mark.asyncio
async def test_alert_ingest_is_idempotent(db, fake_clock):
    await db.execute(
        "INSERT INTO sources(id,name,owner_group,region,tier,state_affiliated,class)"
        " VALUES('usgs','USGS','usgs','NA',1,0,'primary_alert')"
    )
    await db.execute(
        "INSERT INTO feeds(id,source_id,url,kind) VALUES(1,'usgs','http://x/geojson','json_alert')"
    )
    await db.commit()

    feed = dict(db._fetchone("SELECT * FROM feeds WHERE id=1"))
    event = {
        "alert_id": "usgs:abc123", "type": "quake",
        "title": "M 5.1 - 10km NNE of Somewhere", "severity": 3,
        "at": int(fake_clock.now()), "url": None, "fields": {},
    }
    sse = SSEHub()

    await ingest_alerts(feed, [event], db, fake_clock, sse)
    await ingest_alerts(feed, [event], db, fake_clock, sse)

    articles = await db.fetchall("SELECT id FROM articles")
    clusters = await db.fetchall("SELECT id FROM clusters")
    assert len(articles) == 1
    assert len(clusters) == 1
