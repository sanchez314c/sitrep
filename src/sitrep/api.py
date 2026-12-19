"""FastAPI endpoints per ARCHITECTURE section 8 and IMPLEMENT.md API contract."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter()


# --- helpers ---

def _cluster_card(row: dict | Any) -> dict:
    """Build a ClusterCard from a DB row."""
    if hasattr(row, "keys"):
        d = dict(row)
    else:
        d = row
    entities = []
    if d.get("entities_json"):
        try:
            entities = json.loads(d["entities_json"])
        except (json.JSONDecodeError, TypeError):
            pass
    return {
        "id": d["id"],
        "title": d.get("llm_title") or d.get("rep_title", ""),
        "summary": d.get("summary"),
        "severity": d.get("severity", 1),
        "severity_src": d.get("severity_src", "heuristic"),
        "severity_reason": d.get("severity_reason"),
        "label": d.get("confirm_label", "SINGLE_SOURCE"),
        "unverified_high": bool(d.get("unverified_high", 0)),
        "independent_count": d.get("independent_count", 0),
        "state_count": d.get("state_count", 0),
        "member_count": d.get("member_count", 0),
        "x_count": d.get("x_count", 0),
        "regions": [d.get("region")] if d.get("region") else [],
        "region": d.get("region"),
        "country": d.get("country"),
        "category": d.get("category"),
        "claims_status": d.get("claims_status"),
        "claims_note": d.get("claims_note"),
        "first_seen_at": d.get("first_seen_at", 0),
        "last_update_at": d.get("last_update_at", 0),
        "rank": d.get("rank", 0.0),
        "is_alert": bool(d.get("is_alert", 0)),
    }


def _member_dict(row: dict | Any) -> dict:
    if hasattr(row, "keys"):
        d = dict(row)
    else:
        d = row
    return {
        "id": d.get("id"),
        "source": d.get("source_id", ""),
        "source_id": d.get("source_id", ""),
        "tier": 0,
        "state_affiliated": False,
        "class": "news",
        "title": d.get("title", ""),
        "url": d.get("url", ""),
        "published_at": d.get("published_at", 0),
        "origin_key": d.get("origin_key", ""),
    }


# --- Endpoints ---

@router.get("/api/clusters")
async def list_clusters(
    request: Request,
    region: Optional[str] = None,
    category: Optional[str] = None,
    min_sources: Optional[int] = None,
    min_sev: Optional[int] = None,
    hide_state: Optional[int] = None,
    hide_x: Optional[int] = None,
    label: Optional[str] = None,
    since: Optional[int] = None,
    sort: str = "rank",
    limit: int = Query(default=50, le=200),
    cursor: Optional[str] = None,
) -> JSONResponse:
    db = request.app.state.db
    conditions = ["hidden=0", "merged_into IS NULL"]
    params: list = []

    if region:
        conditions.append("region=?")
        params.append(region)
    if category:
        conditions.append("category=?")
        params.append(category)
    if min_sources:
        conditions.append("independent_count>=?")
        params.append(min_sources)
    if min_sev:
        conditions.append("severity>=?")
        params.append(min_sev)
    if hide_state:
        conditions.append("confirm_label!='STATE_MEDIA_ONLY'")
    if hide_x:
        conditions.append("confirm_label!='X_ONLY'")
    if label:
        conditions.append("confirm_label=?")
        params.append(label)
    if since:
        conditions.append("last_update_at>=?")
        params.append(since)

    order = "rank DESC, id DESC"
    if sort == "recent":
        order = "last_update_at DESC, id DESC"
    elif sort == "severity":
        order = "severity DESC, last_update_at DESC, id DESC"

    where = " AND ".join(conditions)
    if cursor:
        # keyset pagination on (rank, id)
        try:
            parts = cursor.split("_")
            cr, ci = float(parts[0]), int(parts[1])
            conditions.append("(rank < ? OR (rank = ? AND id < ?))")
            params.extend([cr, cr, ci])
            where = " AND ".join(conditions)
        except (ValueError, IndexError):
            pass

    sql = f"SELECT * FROM clusters WHERE {where} ORDER BY {order} LIMIT ?"
    params.append(limit + 1)
    rows = await db.fetchall(sql, params)

    items = [_cluster_card(r) for r in rows[:limit]]
    next_cursor = None
    if len(rows) > limit:
        last = items[-1]
        next_cursor = f"{last['rank']}_{last['id']}"

    return JSONResponse({"items": items, "next_cursor": next_cursor})


@router.get("/api/clusters/{cluster_id}")
async def get_cluster(request: Request, cluster_id: int) -> JSONResponse:
    db = request.app.state.db
    row = await db.fetchone("SELECT * FROM clusters WHERE id=?", (cluster_id,))
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)

    card = _cluster_card(row)
    members_rows = await db.fetchall(
        "SELECT * FROM articles WHERE cluster_id=? ORDER BY published_at DESC",
        (cluster_id,),
    )
    members = [_member_dict(r) for r in members_rows]

    entities = []
    if row["entities_json"]:
        try:
            entities = json.loads(row["entities_json"])
        except (json.JSONDecodeError, TypeError):
            pass

    card["members"] = members
    card["entities"] = entities
    return JSONResponse(card)


@router.get("/api/ticker")
async def ticker(
    request: Request,
    limit: int = Query(default=50, le=200),
    min_sev: Optional[int] = None,
) -> JSONResponse:
    db = request.app.state.db
    conditions = ["hidden=0", "merged_into IS NULL"]
    params: list = []
    if min_sev:
        conditions.append("severity>=?")
        params.append(min_sev)
    else:
        conditions.append("(severity>=3 OR confirm_label='CONFIRMED')")
    where = " AND ".join(conditions)
    sql = f"SELECT * FROM clusters WHERE {where} ORDER BY last_update_at DESC LIMIT ?"
    params.append(limit)
    rows = await db.fetchall(sql, params)
    return JSONResponse({"items": [_cluster_card(r) for r in rows], "next_cursor": None})


@router.get("/api/search")
async def search(
    request: Request,
    q: str = "",
    since: Optional[int] = None,
    limit: int = Query(default=50, le=200),
) -> JSONResponse:
    db = request.app.state.db
    if not q:
        return JSONResponse({"items": [], "next_cursor": None})
    # sanitize FTS query: quote each token
    tokens = q.split()
    safe_q = " ".join(f'"{t}"' for t in tokens if t)
    try:
        sql = (
            "SELECT a.cluster_id,"
            " snippet(articles_fts, 0, '', '', '...', 20) as snip,"
            " a.title, a.url, a.published_at"
            " FROM articles_fts f JOIN articles a ON f.rowid = a.id"
            " WHERE articles_fts MATCH ?"
        )
        params: list = [safe_q]
        if since:
            sql += " AND a.published_at >= ?"
            params.append(since)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        rows = await db.fetchall(sql, params)
    except Exception:
        return JSONResponse({"items": [], "next_cursor": None})

    # group by cluster_id, pick best match per cluster, build ClusterCard + snippet
    seen_clusters: set = set()
    cluster_ids: list = []
    snippet_map: dict = {}
    for r in rows:
        cid = r["cluster_id"]
        if cid and cid not in seen_clusters:
            seen_clusters.add(cid)
            cluster_ids.append(cid)
            snippet_map[cid] = r["snip"] or ""

    items = []
    if cluster_ids:
        placeholders = ",".join("?" for _ in cluster_ids)
        cl_rows = await db.fetchall(
            f"SELECT * FROM clusters WHERE id IN ({placeholders})", cluster_ids,
        )
        cl_map = {dict(r)["id"]: dict(r) for r in cl_rows}
        for cid in cluster_ids:
            cl = cl_map.get(cid)
            if cl:
                card = _cluster_card(cl)
                card["snippet"] = snippet_map.get(cid, "")
                items.append(card)

    return JSONResponse({"items": items, "next_cursor": None})


@router.get("/api/alerts")
async def alerts(
    request: Request,
    type: Optional[str] = None,
    since: Optional[int] = None,
) -> JSONResponse:
    db = request.app.state.db
    conditions = ["alert_json IS NOT NULL"]
    params: list = []
    if type:
        conditions.append("json_extract(alert_json, '$.type')=?")
        params.append(type)
    if since:
        conditions.append("published_at>=?")
        params.append(since)
    where = " AND ".join(conditions)
    sql = f"SELECT * FROM articles WHERE {where} ORDER BY published_at DESC LIMIT 100"
    rows = await db.fetchall(sql, params)
    items = []
    for r in rows:
        try:
            alert = json.loads(r["alert_json"])
        except (json.JSONDecodeError, TypeError):
            continue
        alert["cluster_id"] = r["cluster_id"]
        items.append(alert)
    return JSONResponse({"items": items, "next_cursor": None})


@router.get("/api/brief")
async def brief(request: Request) -> JSONResponse:
    db = request.app.state.db
    row = await db.fetchone(
        "SELECT * FROM briefs ORDER BY created_at DESC LIMIT 1"
    )
    if not row:
        return JSONResponse(None)
    try:
        body = json.loads(row["body_json"])
    except (json.JSONDecodeError, TypeError):
        body = {}
    return JSONResponse({
        "id": row["id"],
        "created_at": row["created_at"],
        "model": row["model"],
        "headline": row["headline"],
        "bullets": body.get("bullets", []),
        "watch": body.get("watch", []),
        "caveats": body.get("caveats"),
    })


@router.get("/api/sources")
async def list_sources(request: Request) -> JSONResponse:
    db = request.app.state.db
    rows = await db.fetchall(
        "SELECT s.*, f.id as feed_id, f.url as feed_url, f.state as feed_state,"
        " f.interval_s, f.last_ok_at, f.consec_fail, f.enabled, f.last_error"
        " FROM sources s LEFT JOIN feeds f ON f.source_id = s.id"
        " ORDER BY s.tier, s.name"
    )
    items = []
    for r in rows:
        d = dict(r)
        # Compute enriched fields for frontend
        feed_id = d.get("feed_id")
        last_ok = d.get("last_ok_at")
        feed_state = d.get("feed_state", "unknown")
        stale = False
        if last_ok and feed_state == "active":
            age = int(time.time()) - last_ok
            stale = age > (d.get("interval_s") or 300) * 3
        # 7-day uptime from health daily
        uptime_7d = 0.0
        items_per_day = 0.0
        p95_latency_ms = 0
        if feed_id:
            health_rows = await db.fetchall(
                "SELECT polls, ok, items_new, p95_latency_ms"
                " FROM feed_health_daily WHERE feed_id=? ORDER BY day DESC LIMIT 7",
                (feed_id,),
            )
            total_polls = sum(h["polls"] for h in health_rows) if health_rows else 0
            total_ok = sum(h["ok"] for h in health_rows) if health_rows else 0
            uptime_7d = round(total_ok / max(1, total_polls), 3)
            total_items = sum(h["items_new"] for h in health_rows) if health_rows else 0
            items_per_day = round(total_items / max(1, len(health_rows)), 1)
            if health_rows:
                p95_latency_ms = max(h["p95_latency_ms"] for h in health_rows)

        items.append({
            "feed_id": feed_id,
            "name": d.get("name", ""),
            "source_id": d.get("id", ""),
            "tier": d.get("tier", 4),
            "state_affiliated": bool(d.get("state_affiliated", 0)),
            "class": d.get("class", "news"),
            "interval_s": d.get("interval_s", 0),
            "last_ok_at": last_ok,
            "uptime_7d": uptime_7d,
            "items_per_day": items_per_day,
            "p95_latency_ms": p95_latency_ms,
            "state": feed_state,
            "stale": stale,
            "enabled": bool(d.get("enabled", 1)),
            "last_error": d.get("last_error"),
        })
    return JSONResponse({"items": items, "next_cursor": None})


@router.get("/api/sources/{feed_id}/history")
async def source_history(request: Request, feed_id: int) -> JSONResponse:
    db = request.app.state.db
    rows = await db.fetchall(
        "SELECT * FROM feed_health_daily WHERE feed_id=? ORDER BY day DESC LIMIT 7",
        (feed_id,),
    )
    return JSONResponse({"items": [dict(r) for r in rows]})


@router.post("/api/feeds/{feed_id}/poll")
async def force_poll(request: Request, feed_id: int) -> JSONResponse:
    db = request.app.state.db
    await db.execute("UPDATE feeds SET next_due_at=0 WHERE id=?", (feed_id,))
    await db.commit()
    return JSONResponse({"ok": True})


class PatchFeed(BaseModel):
    enabled: Optional[bool] = None
    interval_s: Optional[int] = None


@router.patch("/api/feeds/{feed_id}")
async def patch_feed(request: Request, feed_id: int, body: PatchFeed) -> JSONResponse:
    db = request.app.state.db
    updates = []
    params: list = []
    if body.enabled is not None:
        updates.append("enabled=?")
        params.append(int(body.enabled))
    if body.interval_s is not None:
        updates.append("interval_s=?")
        params.append(body.interval_s)
    if updates:
        params.append(feed_id)
        await db.execute(f"UPDATE feeds SET {','.join(updates)} WHERE id=?", params)
        await db.commit()
    return JSONResponse({"ok": True})


class PatchSource(BaseModel):
    tier: Optional[int] = None
    state_affiliated: Optional[bool] = None


@router.patch("/api/sources/{source_id}")
async def patch_source(request: Request, source_id: str, body: PatchSource) -> JSONResponse:
    db = request.app.state.db
    updates = []
    params: list = []
    if body.tier is not None:
        updates.append("tier=?")
        params.append(body.tier)
    if body.state_affiliated is not None:
        updates.append("state_affiliated=?")
        params.append(int(body.state_affiliated))
    if updates:
        params.append(source_id)
        await db.execute(f"UPDATE sources SET {','.join(updates)} WHERE id=?", params)
        await db.commit()
    return JSONResponse({"ok": True})


class DetachBody(BaseModel):
    article_id: int


@router.post("/api/clusters/{cluster_id}/detach")
async def detach_article(request: Request, cluster_id: int, body: DetachBody) -> JSONResponse:
    db = request.app.state.db
    await db.execute(
        "UPDATE articles SET cluster_id=NULL WHERE id=? AND cluster_id=?",
        (body.article_id, cluster_id),
    )
    await db.execute(
        "UPDATE clusters SET member_count=member_count-1 WHERE id=? AND member_count>0",
        (cluster_id,),
    )
    await db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/clusters/{cluster_id}/hide")
async def hide_cluster(request: Request, cluster_id: int) -> JSONResponse:
    db = request.app.state.db
    await db.execute("UPDATE clusters SET hidden=1 WHERE id=?", (cluster_id,))
    await db.commit()
    return JSONResponse({"ok": True})


@router.get("/api/status")
async def status(request: Request) -> JSONResponse:
    db = request.app.state.db
    app = request.app

    feeds_total = 0
    feeds_ok = 0
    row = await db.fetchone("SELECT COUNT(*) as n FROM feeds WHERE enabled=1")
    if row:
        feeds_total = row["n"]
    row = await db.fetchone(
        "SELECT COUNT(*) as n FROM feeds WHERE enabled=1 AND state='active'"
    )
    if row:
        feeds_ok = row["n"]

    llm_state = "off"
    budget_used = 0.0
    tokens_today = 0
    queue_depth = 0
    x_state = "off"
    x_posts_today = 0
    x_post_cap = 600
    uptime_s = 0

    if hasattr(app.state, "llm_pipeline"):
        p = app.state.llm_pipeline
        llm_state = p.llm_state
        budget_used = p.budget_pct
        tokens_today = p._tokens_today

    row = await db.fetchone("SELECT COUNT(*) as n FROM llm_queue")
    if row:
        queue_depth = row["n"]

    if hasattr(app.state, "x_ingester"):
        xi = app.state.x_ingester
        x_posts_today = xi._posts_today
        x_post_cap = app.state.config.x_daily_post_cap
        x_state = "capped" if xi._posts_today >= x_post_cap else "ok"
        if not app.state.config.x_bearer_token:
            x_state = "off"

    if hasattr(app.state, "start_time"):
        uptime_s = int(time.time() - app.state.start_time)

    return JSONResponse({
        "llm_state": llm_state,
        "budget_used": budget_used,
        "tokens_today": tokens_today,
        "queue_depth": queue_depth,
        "feeds_ok": feeds_ok,
        "feeds_total": feeds_total,
        "x_state": x_state,
        "x_posts_today": x_posts_today,
        "x_post_cap": x_post_cap,
        "uptime_s": uptime_s,
        "version": "0.1.0",
    })


@router.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})
