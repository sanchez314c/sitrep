"""Regression tests for the static-asset mount and cluster hydration.

Two defects found in review:
- index.html references /static/app.js but the app mounted StaticFiles at "/",
  so the SPA shipped with no CSS and no JS.
- ClusterEngine started with _next_cluster_id = 1 on every boot, so after a
  restart new clusters reused ids that already existed.
"""
import pytest
from fastapi.testclient import TestClient

from sitrep.cluster import ClusterEngine


def test_static_assets_and_root_serve(config):
    from sitrep.app import create_app

    app = create_app(config)
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "<html" in root.text.lower()
        for path in ("/static/app.js", "/static/style.css"):
            r = client.get(path)
            assert r.status_code == 200, path
            assert len(r.content) > 1000, path
        # index.html must reference the paths that actually resolve
        assert "/static/app.js" in root.text


def test_hydrate_pins_ids_and_advances_counter(fake_clock):
    engine = ClusterEngine()
    rows = [
        {"id": 41, "rep_title": "Earthquake strikes Turkey killing hundreds",
         "summary": None, "rep_tier": 2, "last_update_at": fake_clock.now()},
        {"id": 97, "rep_title": "Central bank raises rates by 25 basis points",
         "summary": None, "rep_tier": 1, "last_update_at": fake_clock.now()},
    ]
    hydrated = engine.hydrate_from_rows(rows)

    assert hydrated == 2
    assert engine._next_cluster_id == 98
    assert set(engine.clusters) == {41, 97}

    # a near-identical headline joins the hydrated cluster instead of creating one
    cid, is_new = engine.assign(
        1001, "Earthquake strikes Turkey killing hundreds dead", None, 2,
        fake_clock.now(),
    )
    assert cid == 41
    assert is_new is False


@pytest.mark.asyncio
async def test_engine_ids_are_seeded_from_existing_rows(db, fake_clock):
    """The lifespan path: max(id)+1 so a restart cannot reissue an existing id."""
    await db.execute(
        "INSERT INTO clusters(id,rep_title,first_seen_at,last_update_at,severity)"
        " VALUES(500,'Some old story',0,0,2)"
    )
    await db.commit()
    row = await db.fetchone("SELECT COALESCE(MAX(id),0) AS m FROM clusters")
    engine = ClusterEngine()
    engine.set_next_id(int(row["m"]) + 1)
    cid, is_new = engine.assign(
        1, "A brand new unrelated headline about municipal budgets", None, 3,
        fake_clock.now(),
    )
    assert is_new is True
    assert cid == 501
