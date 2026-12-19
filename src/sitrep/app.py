"""FastAPI application with lifespan, background tasks, and SSE hub."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Dict, List, Set

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from sitrep.api import router
from sitrep.clock import WallClock
from sitrep.cluster import ClusterEngine
from sitrep.config import Config
from sitrep.corroboration import OriginInfo, compute_corroboration
from sitrep.db import Database
from sitrep.fetch.scheduler import Scheduler
from sitrep.fetch.x import XIngester
from sitrep.llm import AnthropicCompatClient, LLMPipeline, FakeLLM
from sitrep.maintenance import checkpoint, merge_pass, prune
from sitrep.severity import (
    compute_rank, count_risk_keywords, heuristic_severity_news, x_cluster_severity_cap,
)
from sitrep.sources_seed import X_HANDLES, seed

logger = logging.getLogger("sitrep.app")


# --- SSE Hub ---

class SSEHub:
    """In-memory fan-out for Server-Sent Events."""

    def __init__(self) -> None:
        self._clients: Dict[int, asyncio.Queue] = {}
        self._next_id = 0
        self._last_events: List[dict] = []  # ring buffer for replay
        self._max_replay = 500
        self._coalesce: Dict[int, float] = {}  # cluster_id -> last_sent_ts

    def add_client(self) -> tuple[int, asyncio.Queue]:
        cid = self._next_id
        self._next_id += 1
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._clients[cid] = q
        return cid, q

    def remove_client(self, cid: int) -> None:
        self._clients.pop(cid, None)

    async def broadcast(self, event_type: str, data: dict, event_id: int | None = None,
                        cluster_id: int | None = None) -> None:
        # coalescing for cluster_update
        if event_type == "cluster_update" and cluster_id is not None:
            now = time.time()
            last = self._coalesce.get(cluster_id, 0)
            if now - last < 3.0:
                return
            self._coalesce[cluster_id] = now

        event = {"type": event_type, "data": data, "id": event_id}
        self._last_events.append(event)
        if len(self._last_events) > self._max_replay:
            self._last_events = self._last_events[-self._max_replay:]

        dead = []
        for cid, q in self._clients.items():
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # slow client: send resync
                try:
                    q.put_nowait({"type": "resync", "data": {}, "id": None})
                except asyncio.QueueFull:
                    dead.append(cid)
        for cid in dead:
            self._clients.pop(cid, None)

    def replay_since(self, last_event_id: int) -> List[dict]:
        return [e for e in self._last_events if (e.get("id") or 0) > last_event_id][:500]


# --- Ingest worker ---

async def ingest_items(
    feed: dict, items: list, db: Database, engine: ClusterEngine,
    clock: WallClock, sse: SSEHub,
) -> None:
    """Single-consumer ingest: normalize, dedup, cluster, persist."""
    now = clock.now()
    for item in items:
        # exact dedup by url_key
        existing = await db.fetchone(
            "SELECT id FROM articles WHERE url_key=?", (item["url_key"],)
        )
        if existing:
            continue

        # title dedup within same source
        existing_title = await db.fetchone(
            "SELECT id FROM articles WHERE source_id=? AND title_key=?"
            " AND published_at>=?",
            (item["source_id"], item["title_key"], item["published_at"] - 86400),
        )
        if existing_title:
            await db.execute(
                "UPDATE articles SET revision_count=revision_count+1 WHERE id=?",
                (existing_title["id"],),
            )
            continue

        # get source info for clustering
        source = await db.fetchone("SELECT * FROM sources WHERE id=?", (item["source_id"],))
        tier = source["tier"] if source else 3

        # insert article (without cluster_id yet) — insert_ignoring returns None
        # when the url_key already exists, never a stale rowid.
        art_id = await db.insert_ignoring(
            "INSERT OR IGNORE INTO articles(feed_id, source_id, url, canon_url, url_key,"
            " title, title_key, summary, published_at, first_seen_at,"
            " wire_origin, origin_key, backfill)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                item["feed_id"], item["source_id"], item["url"], item["canon_url"],
                item["url_key"], item["title"], item["title_key"], item["summary"],
                item["published_at"], item["first_seen_at"],
                item["wire_origin"], item["origin_key"], item["backfill"],
            ),
        )
        if art_id is None:
            continue  # race: another task inserted this url_key first

        # cluster
        cluster_id, is_new = engine.assign(
            art_id, item["title"], item["summary"], tier, item["published_at"],
        )

        # create or update cluster row BEFORE setting FK on article
        # Use INSERT OR IGNORE since concurrent tasks may race to create the same cluster
        if is_new:
            await db.execute(
                "INSERT OR IGNORE INTO clusters(id, rep_title, first_seen_at, last_update_at,"
                " member_count, severity, heur_severity)"
                " VALUES(?,?,?,?,1,1,1)",
                (cluster_id, item["title"], item["published_at"], int(now)),
            )
        await db.execute(
            "UPDATE clusters SET last_update_at=?, member_count=member_count+1"
            " WHERE id=?",
            (int(now), cluster_id),
        )

        # update article cluster_id
        await db.execute(
            "UPDATE articles SET cluster_id=? WHERE id=?", (cluster_id, art_id)
        )

        # update cluster origins
        await db.execute(
            "INSERT INTO cluster_origins(cluster_id, origin_key, tier, region, state, class, n)"
            " VALUES(?,?,?,?,?,?,1)"
            " ON CONFLICT(cluster_id, origin_key) DO UPDATE SET n=n+1,"
            " tier=MIN(tier, excluded.tier)",
            (
                cluster_id, item["origin_key"], tier,
                source["region"] if source else "GLOBAL",
                int(source["state_affiliated"]) if source else 0,
                source["class"] if source else "news",
            ),
        )

        # recompute corroboration
        origin_rows = await db.fetchall(
            "SELECT * FROM cluster_origins WHERE cluster_id=?", (cluster_id,)
        )
        origins = [
            OriginInfo(
                origin_key=r["origin_key"], tier=r["tier"],
                region=r["region"], state_affiliated=bool(r["state"]),
                source_class=r["class"],
            )
            for r in origin_rows
        ]
        corr = compute_corroboration(origins)

        # heuristic severity
        is_primary = any(o.source_class == "primary_alert" for o in origins)
        sev, unverified_high, reason = heuristic_severity_news(
            item["title"], corr["independent_count"], is_primary, corr["confirm_label"],
        )

        # X-only cap
        if corr["confirm_label"] == "X_ONLY":
            keyword_count = count_risk_keywords(item["title"])
            sev, unverified_high = x_cluster_severity_cap(sev, unverified_high, keyword_count)

        # rank
        age_hours = max(0, (now - item["published_at"]) / 3600)
        rank = compute_rank(sev, age_hours, corr["corroboration"], corr["confirm_label"])

        await db.execute(
            "UPDATE clusters SET independent_count=?, state_count=?, x_count=?,"
            " corroboration=?, confirm_label=?, region_count=?,"
            " heur_severity=?, severity=?, severity_src='heuristic',"
            " severity_reason=?, unverified_high=?, rank=?"
            " WHERE id=?",
            (
                corr["independent_count"], corr["state_count"], corr["x_count"],
                corr["corroboration"], corr["confirm_label"], corr["region_count"],
                sev, sev, reason, int(unverified_high), rank, cluster_id,
            ),
        )
        await db.commit()

        # SSE events
        if is_new:
            eid = await db.emit_event("cluster_new", cluster_id, _cluster_card_dict(
                cluster_id, item["title"], sev, corr["confirm_label"], rank, now,
                corr, unverified_high,
            ))
            await sse.broadcast("cluster_new", _cluster_card_dict(
                cluster_id, item["title"], sev, corr["confirm_label"], rank, now,
                corr, unverified_high,
            ), event_id=eid, cluster_id=cluster_id)
        else:
            eid = await db.emit_event("cluster_update", cluster_id, {
                "id": cluster_id, "member_count": corr.get("member_count", 0),
                "independent_count": corr["independent_count"],
                "severity": sev, "label": corr["confirm_label"],
            })
            await sse.broadcast("cluster_update", {
                "id": cluster_id, "severity": sev,
                "label": corr["confirm_label"], "rank": rank,
                "member_count": corr.get("member_count", 0),
                "independent_count": corr["independent_count"],
                "x_count": corr["x_count"], "state_count": corr["state_count"],
                "summary": None, "last_update_at": int(now),
            }, event_id=eid, cluster_id=cluster_id)

        # enqueue for LLM classification only when it can change what Jason sees:
        # sev>=3 stories and official/primary-alert clusters. The flash lane
        # classifies 5/min, so anything looser just builds an unread backlog.
        if sev >= 3 or corr["confirm_label"] == "OFFICIAL":
            queued = await db.fetchone(
                "SELECT COUNT(*) AS n FROM llm_queue q JOIN clusters c ON c.id=q.cluster_id"
                " WHERE c.severity >= 3"
            )
            if (queued["n"] if queued else 0) < 400:
                await db.execute(
                    "INSERT OR IGNORE INTO llm_queue(cluster_id, reason, priority, enqueued_at)"
                    " VALUES(?, 'classify', ?, ?)",
                    (cluster_id, sev, int(now)),
                )
                await db.commit()

        # breaking event
        if sev >= 3 and corr["confirm_label"] in ("CONFIRMED", "OFFICIAL"):
            await sse.broadcast("breaking", _cluster_card_dict(
                cluster_id, item["title"], sev, corr["confirm_label"], rank, now,
                corr, unverified_high,
            ), cluster_id=cluster_id)


def _cluster_card_dict(cid, title, sev, label, rank, now, corr, uv):
    return {
        "id": cid, "title": title, "severity": sev, "label": label,
        "rank": rank, "last_update_at": int(now),
        "independent_count": corr["independent_count"],
        "member_count": corr.get("member_count", 0),
        "unverified_high": uv,
    }


async def ingest_alerts(
    feed: dict, events: list, db: Database, clock: WallClock, sse: SSEHub,
) -> None:
    """Ingest alert events into articles + clusters."""
    now = clock.now()
    source = await db.fetchone("SELECT * FROM sources WHERE id=?", (feed["source_id"],))
    if not source:
        return

    for ev in events:
        alert_id = ev.get("alert_id", "")
        import hashlib
        ukey = hashlib.sha1(alert_id.encode()).digest()
        # dedup by the same key that is actually stored (sha1 of alert_id)
        existing = await db.fetchone(
            "SELECT id FROM articles WHERE url_key=?", (ukey,)
        )
        if existing:
            continue

        art_id = await db.insert_ignoring(
            "INSERT OR IGNORE INTO articles(feed_id, source_id, url, canon_url, url_key,"
            " title, title_key, summary, published_at, first_seen_at,"
            " wire_origin, origin_key, backfill, alert_json)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                feed["id"], feed["source_id"],
                ev.get("url") or "",
                ev.get("url") or alert_id,
                ukey,
                ev.get("title", ""),
                hashlib.sha1(ev.get("title", "").lower().encode()).digest(),
                None,
                ev.get("at") or int(now),
                int(now),
                None,
                f"owner:{source['owner_group']}",
                0,
                json.dumps(ev),
            ),
        )
        if art_id is None:
            continue

        # create alert cluster
        cluster_id = await db.execute_returning(
            "INSERT INTO clusters(rep_title, first_seen_at, last_update_at,"
            " member_count, severity, heur_severity, severity_src, is_alert,"
            " confirm_label)"
            " VALUES(?,?,?,1,?,?,'heuristic',1,'OFFICIAL')",
            (ev["title"], ev.get("at") or int(now), int(now),
             ev.get("severity", 1), ev.get("severity", 1)),
        )
        await db.execute(
            "UPDATE articles SET cluster_id=? WHERE id=?", (cluster_id, art_id)
        )
        await db.commit()

        # SSE
        await sse.broadcast("alert", ev, cluster_id=cluster_id)


# --- X post ingest ---

async def ingest_x_posts(
    handle: str, posts: list, db: Database, engine: ClusterEngine,
    clock: WallClock, sse: SSEHub,
) -> None:
    """Ingest X posts as articles."""
    now = clock.now()
    source = await db.fetchone("SELECT * FROM sources WHERE id=?", (f"x:{handle.lower()}",))
    if not source:
        return

    for post in posts:
        import hashlib
        tweet_id = post.get("tweet_id", "")
        ukey = hashlib.sha1(f"x:{tweet_id}".encode()).digest()

        existing = await db.fetchone("SELECT id FROM articles WHERE url_key=?", (ukey,))
        if existing:
            continue

        title = post.get("text", "")[:200]
        tkey = hashlib.sha1(title.lower().encode()).digest()

        art_id = await db.insert_ignoring(
            "INSERT OR IGNORE INTO articles(feed_id, source_id, url, canon_url, url_key,"
            " title, title_key, summary, published_at, first_seen_at,"
            " wire_origin, origin_key, backfill)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                0, source["id"],
                f"https://x.com/{handle}/status/{tweet_id}",
                f"https://x.com/{handle}/status/{tweet_id}",
                ukey, title, tkey, None,
                int(now), int(now), None,
                f"owner:{source['owner_group']}", 0,
            ),
        )
        if art_id is None:
            continue

        tier = source["tier"]
        cluster_id, is_new = engine.assign(art_id, title, None, tier, now)

        if is_new:
            await db.execute(
                "INSERT OR IGNORE INTO clusters(id, rep_title, first_seen_at, last_update_at, member_count)"
                " VALUES(?,?,?,?,1)",
                (cluster_id, title, int(now), int(now)),
            )
        await db.execute(
            "UPDATE clusters SET last_update_at=?, member_count=member_count+1 WHERE id=?",
            (int(now), cluster_id),
        )
        await db.execute("UPDATE articles SET cluster_id=? WHERE id=?", (cluster_id, art_id))

        # update origins
        await db.execute(
            "INSERT INTO cluster_origins(cluster_id, origin_key, tier, region, state, class, n)"
            " VALUES(?,?,?,?,?,?,1)"
            " ON CONFLICT(cluster_id, origin_key) DO UPDATE SET n=n+1",
            (cluster_id, f"owner:{source['owner_group']}", tier,
             source["region"], int(source["state_affiliated"]), source["class"]),
        )
        await db.commit()


# --- Lifespan ---

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    config = app.state.config
    clock = WallClock()
    db = Database(config.db_path, clock)
    await db.init()

    # Seed sources
    project_root = Path(__file__).resolve().parent.parent.parent
    research_dir = project_root / "research"
    if research_dir.exists():
        count = await asyncio.to_thread(seed, research_dir, config.data_dir, db)
        logger.info("Seeded %d sources", count)

    app.state.db = db
    app.state.clock = clock
    app.state.start_time = time.time()
    sse = SSEHub()
    app.state.sse = sse
    engine = ClusterEngine()
    # Re-seed ids and recent centroids: without this a restart reissues ids that
    # already exist and new coverage cannot join clusters created before it.
    hydrate_rows = await db.fetchall(
        "SELECT id, rep_title, summary, tier_min AS rep_tier, last_update_at"
        " FROM clusters WHERE hidden=0 AND merged_into IS NULL AND last_update_at >= ?",
        (int(clock.now()) - 48 * 3600,),
    )
    hydrated = engine.hydrate_from_rows([dict(r) for r in hydrate_rows])
    logger.info("Hydrated %d clusters from the database", hydrated)
    app.state.engine = engine

    # LLM pipeline
    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=60, max_keepalive_connections=30),
        timeout=httpx.Timeout(connect=5, read=15, write=5, pool=10),
        follow_redirects=True,
    )
    app.state.http_client = http_client

    llm_client = AnthropicCompatClient(config, http_client)
    pipeline = LLMPipeline(db, config, llm_client, clock)
    # The daily budget counter lives in memory; seed it from today's calls so a
    # restart cannot reset the spend cap.
    today = time.strftime("%Y-%m-%d", time.gmtime(clock.now()))
    spent = await db.fetchone(
        "SELECT COALESCE(SUM(tokens_in+tokens_out),0) AS n FROM llm_calls"
        " WHERE date(at,'unixepoch')=?", (today,)
    )
    pipeline._tokens_today = int(spent["n"] or 0) if spent else 0
    logger.info("LLM tokens already spent today: %d", pipeline._tokens_today)
    app.state.llm_pipeline = pipeline

    tasks: List[asyncio.Task] = []

    if not config.disable_network_tasks:
        # Scheduler
        scheduler = Scheduler(
            db, config, clock, http_client,
            on_items=lambda f, items: ingest_items(f, items, db, engine, clock, sse),
            on_alert=lambda f, events: ingest_alerts(f, events, db, clock, sse),
        )
        tasks.append(asyncio.create_task(scheduler.run()))

        # X ingester
        if config.x_bearer_token:
            x_handles = [xh["handle"] for xh in X_HANDLES]
            x_ingester = XIngester(
                db, config, clock, http_client,
                on_posts=lambda h, posts: ingest_x_posts(h, posts, db, engine, clock, sse),
            )
            app.state.x_ingester = x_ingester
            tasks.append(asyncio.create_task(x_ingester.run(x_handles)))

    # LLM worker: process classify queue
    async def llm_worker():
        while True:
            try:
                await asyncio.sleep(config.flash_batch_cadence_s)
                if not pipeline._rate_ok():
                    continue
                rows = await db.fetchall(
                    "SELECT q.*, c.rep_title, c.summary, c.severity, c.member_count,"
                    " c.independent_count, c.confirm_label"
                    " FROM llm_queue q JOIN clusters c ON q.cluster_id=c.id"
                    " WHERE q.attempts < 3"
                    " ORDER BY q.priority DESC, q.enqueued_at ASC LIMIT 5",
                )
                if not rows:
                    continue
                clusters_to_classify = []
                for r in rows:
                    arts = await db.fetchall(
                        "SELECT title, summary FROM articles WHERE cluster_id=? LIMIT 10",
                        (r["cluster_id"],),
                    )
                    clusters_to_classify.append({
                        "id": r["cluster_id"],
                        "rep_title": r["rep_title"],
                        "members": [
                            {"title": a["title"], "summary": a["summary"]} for a in arts
                        ],
                        "member_count": r["member_count"],
                        "independent_count": r["independent_count"],
                        "confirm_label": r["confirm_label"],
                    })
                results = await pipeline.classify_batch(clusters_to_classify)
                # bound retries even if the model returns nothing for a cluster
                for r in rows:
                    await db.execute(
                        "UPDATE llm_queue SET attempts=attempts+1 WHERE cluster_id=?",
                        (r["cluster_id"],),
                    )
                by_cid = {item.cid: item for item in results}
                for r in rows:
                    cid = r["cluster_id"]
                    result = by_cid.get(cid)
                    if result is None:
                        continue
                    try:
                        row = await db.fetchone(
                            "SELECT severity, confirm_label FROM clusters WHERE id=?", (cid,)
                        )
                        if row is None:
                            await db.execute("DELETE FROM llm_queue WHERE cluster_id=?", (cid,))
                            continue
                        # Server-side severity clamp: 4-5 need corroboration or a
                        # primary source; the model may raise but never lower.
                        allowed_max = 5 if row["confirm_label"] in ("CONFIRMED", "OFFICIAL") else 3
                        llm_sev = max(1, min(int(result.severity), allowed_max))
                        new_sev = max(int(row["severity"]), llm_sev)
                        await db.execute(
                            "UPDATE clusters SET category=?, region=?, country=?,"
                            " summary=?, entities_json=?, severity=?, severity_src='llm',"
                            " severity_reason=COALESCE(?, severity_reason),"
                            " claims_status=?, claims_note=?, llm_status='done', llm_at=?"
                            " WHERE id=?",
                            (
                                result.category, result.region, result.country,
                                result.summary, json.dumps(result.entities),
                                new_sev, result.severity_reason,
                                result.claims_status, result.claims_note,
                                int(clock.now()), cid,
                            ),
                        )
                        await db.execute("DELETE FROM llm_queue WHERE cluster_id=?", (cid,))
                    except (TypeError, ValueError) as exc:
                        # one malformed model row must not cost the whole batch
                        logger.warning("Skipping unparseable classify result for %s: %s", cid, exc)
                        continue
                await db.commit()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("LLM worker error")

    if not config.disable_network_tasks and config.llm_api_key:
        tasks.append(asyncio.create_task(llm_worker()))

    # Situation brief: first one early (cold start), then every brief_interval_s.
    async def brief_loop():
        first = True
        while True:
            try:
                await asyncio.sleep(60 if first else config.brief_interval_s)
                first = False
                prev = await db.fetchone(
                    "SELECT body_json FROM briefs ORDER BY created_at DESC LIMIT 1"
                )
                prev_bullets = []
                if prev and prev["body_json"]:
                    try:
                        prev_bullets = json.loads(prev["body_json"]).get("bullets", [])
                    except (json.JSONDecodeError, TypeError):
                        prev_bullets = []
                rows = await db.fetchall(
                    "SELECT id, COALESCE(llm_title, rep_title) AS rep_title, summary,"
                    " severity, confirm_label, category, region, member_count,"
                    " independent_count, rank FROM clusters"
                    " WHERE hidden=0 AND merged_into IS NULL AND last_update_at >= ?"
                    " ORDER BY rank DESC LIMIT 25",
                    (int(clock.now()) - 86400,),
                )
                clusters = [dict(r) for r in rows]
                if not clusters:
                    continue
                brief = await pipeline.generate_brief(clusters, prev_bullets)
                if brief is None:
                    continue
                body = brief.model_dump()
                await db.execute(
                    "INSERT INTO briefs(created_at, model, headline, body_json, input_hash)"
                    " VALUES(?,?,?,?,?)",
                    (int(clock.now()), config.llm_model_strong, brief.headline,
                     json.dumps(body), None),
                )
                await db.commit()
                row = await db.fetchone(
                    "SELECT id FROM briefs ORDER BY created_at DESC LIMIT 1"
                )
                await sse.broadcast("brief", {
                    "id": row["id"] if row else None,
                    "created_at": int(clock.now()),
                    "model": config.llm_model_strong,
                    **body,
                })
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("brief loop error")

    if not config.disable_network_tasks and config.llm_api_key:
        tasks.append(asyncio.create_task(brief_loop()))

    # Maintenance: retention prune, cluster merge pass, WAL checkpoint.
    async def maintenance_loop():
        first = True
        while True:
            try:
                await asyncio.sleep(120 if first else 600)
                first = False
                pruned = await prune(db, clock, config)
                merged = await merge_pass(db, engine, clock)
                await checkpoint(db)
                if pruned or merged:
                    logger.info("maintenance: pruned=%d merged=%d", pruned, merged)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("maintenance loop error")

    tasks.append(asyncio.create_task(maintenance_loop()))

    # SSE heartbeat + periodic status push (the UI keeps its pills live from it)
    async def heartbeat():
        while True:
            await asyncio.sleep(20)
            try:
                feeds = await db.fetchone(
                    "SELECT COUNT(*) AS total,"
                    " SUM(CASE WHEN state='active' THEN 1 ELSE 0 END) AS ok"
                    " FROM feeds WHERE enabled=1"
                )
                qd = await db.fetchone("SELECT COUNT(*) AS n FROM llm_queue")
                await sse.broadcast("status", {
                    "llm_state": "ok" if pipeline.circuit.allow_request() else "degraded",
                    "budget_used": round(
                        pipeline._tokens_today / config.daily_token_budget, 4
                    ) if config.daily_token_budget else 0.0,
                    "tokens_today": pipeline._tokens_today,
                    "queue_depth": qd["n"] if qd else 0,
                    "feeds_ok": int(feeds["ok"] or 0) if feeds else 0,
                    "feeds_total": int(feeds["total"] or 0) if feeds else 0,
                    "uptime_s": int(time.time() - app.state.start_time),
                    "version": config.version,
                })
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("status broadcast error")

    tasks.append(asyncio.create_task(heartbeat()))

    yield

    # shutdown
    for t in tasks:
        t.cancel()
    await http_client.aclose()
    db.close()


def create_app(config: Config | None = None) -> FastAPI:
    if config is None:
        config = Config.from_env()

    app = FastAPI(title="SITREP", version="0.1.0", lifespan=lifespan)
    app.state.config = config

    # CSP header middleware
    @app.middleware("http")
    async def csp_header(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self'; img-src 'self' data:"
        )
        return response

    app.include_router(router)

    # SSE endpoint
    @app.get("/api/stream")
    async def sse_stream(request: Request):
        sse: SSEHub = request.app.state.sse
        last_id_header = request.headers.get("Last-Event-ID")
        cid, queue = sse.add_client()

        # replay if Last-Event-ID
        replay = []
        if last_id_header:
            try:
                replay = sse.replay_since(int(last_id_header))
            except (ValueError, TypeError):
                pass

        async def generate():
            # send replay events
            for ev in replay:
                yield _format_sse(ev)
            try:
                while True:
                    try:
                        ev = await asyncio.wait_for(queue.get(), timeout=20.0)
                        yield _format_sse(ev)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                sse.remove_client(cid)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # Static assets under /static (index.html references /static/*), root serves the SPA.
    static_dir = Path(__file__).parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        async def index_html():
            return FileResponse(static_dir / "index.html")

        @app.get("/index.html", include_in_schema=False)
        async def index_alias():
            return FileResponse(static_dir / "index.html")

    return app


def _format_sse(ev: dict) -> str:
    parts = []
    if ev.get("id") is not None:
        parts.append(f"id: {ev['id']}")
    parts.append(f"event: {ev['type']}")
    parts.append(f"data: {json.dumps(ev.get('data', {}))}")
    return "\n".join(parts) + "\n\n"


def main():
    """Console entry point: `sitrep` or `python -m sitrep`."""
    import uvicorn
    config = Config.from_env()
    application = create_app(config)
    uvicorn.run(application, host=config.bind_host, port=config.bind_port, log_level="info")


# Module-level app for `uvicorn sitrep.app:app`
app = create_app()
