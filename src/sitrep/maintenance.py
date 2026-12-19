"""Retention pruning, cluster merge pass, and WAL checkpointing."""
from __future__ import annotations

import logging

from sitrep.clock import Clock
from sitrep.cluster import ClusterEngine
from sitrep.config import Config
from sitrep.corroboration import OriginInfo, compute_corroboration
from sitrep.db import Database

logger = logging.getLogger("sitrep.maintenance")

MERGE_SCORE = 0.72
HEALTH_RETENTION_DAYS = 30


async def prune(db: Database, clock: Clock, config: Config) -> int:
    """Drop articles/clusters past retention. Returns articles removed."""
    now = int(clock.now())
    short_cut = now - config.article_retention_days * 86400
    long_cut = now - 180 * 86400

    def _prune(conn) -> int:
        removed = 0
        # 1. short retention, except articles in high-severity clusters
        removed += conn.execute(
            "DELETE FROM articles WHERE published_at < ? AND (cluster_id IS NULL OR"
            " cluster_id NOT IN (SELECT id FROM clusters WHERE severity >= 4))",
            (short_cut,),
        ).rowcount
        # 2. hard cap for everything else
        removed += conn.execute(
            "DELETE FROM articles WHERE published_at < ?", (long_cut,)
        ).rowcount
        # 3. clusters with no articles left, not recent, not alerts
        conn.execute(
            "DELETE FROM clusters WHERE is_alert=0 AND last_update_at < ? AND id NOT IN"
            " (SELECT DISTINCT cluster_id FROM articles WHERE cluster_id IS NOT NULL)",
            (short_cut,),
        )
        # 4. bookkeeping rows for rows that no longer exist
        conn.execute("DELETE FROM llm_queue WHERE cluster_id NOT IN (SELECT id FROM clusters)")
        #     the classify lane only ever needs what can change the dashboard
        conn.execute(
            "DELETE FROM llm_queue WHERE cluster_id IN"
            " (SELECT id FROM clusters WHERE severity < 3 AND confirm_label != 'OFFICIAL')"
        )
        conn.execute(
            "DELETE FROM cluster_origins WHERE cluster_id NOT IN (SELECT id FROM clusters)"
        )
        conn.execute(
            "DELETE FROM feed_health_daily WHERE day < date('now', ?)",
            (f"-{HEALTH_RETENTION_DAYS} days",),
        )
        conn.commit()
        return removed

    return await db.run(_prune)


async def merge_pass(
    db: Database, engine: ClusterEngine, clock: Clock, min_score: float = MERGE_SCORE,
    window_h: float = 6,
) -> int:
    """Merge in-memory cluster pairs above the threshold and mirror it in SQLite."""
    pairs = sorted(engine.merge_candidates(window_h), key=lambda p: -p[2])
    merged = 0
    for keep_id, absorb_id, score in pairs:
        if score < min_score:
            continue
        if keep_id not in engine.clusters or absorb_id not in engine.clusters:
            continue
        engine.do_merge(keep_id, absorb_id)

        def _apply(conn, keep_id=keep_id, absorb_id=absorb_id) -> None:
            conn.execute(
                "UPDATE articles SET cluster_id=? WHERE cluster_id=?", (keep_id, absorb_id)
            )
            conn.execute(
                "UPDATE clusters SET merged_into=?, hidden=1 WHERE id=?",
                (keep_id, absorb_id),
            )
            conn.execute(
                "DELETE FROM cluster_origins WHERE cluster_id IN (?,?)",
                (keep_id, absorb_id),
            )
            conn.execute(
                "INSERT INTO cluster_origins(cluster_id, origin_key, tier, region, state,"
                " class, n) SELECT ?, a.origin_key, MIN(s.tier), s.region,"
                " s.state_affiliated, s.class, COUNT(*) FROM articles a"
                " JOIN sources s ON s.id=a.source_id WHERE a.cluster_id=?"
                " GROUP BY a.origin_key",
                (keep_id, keep_id),
            )
            conn.execute(
                "UPDATE clusters SET member_count=(SELECT COUNT(*) FROM articles"
                " WHERE cluster_id=?) WHERE id=?",
                (keep_id, keep_id),
            )
            conn.execute("DELETE FROM llm_queue WHERE cluster_id=?", (absorb_id,))
            conn.commit()

        await db.run(_apply)

        # recompute corroboration from the merged origin set
        origin_rows = await db.fetchall(
            "SELECT * FROM cluster_origins WHERE cluster_id=?", (keep_id,)
        )
        corr = compute_corroboration([
            OriginInfo(
                origin_key=r["origin_key"], tier=r["tier"], region=r["region"],
                state_affiliated=bool(r["state"]), source_class=r["class"],
            )
            for r in origin_rows
        ])
        await db.execute(
            "UPDATE clusters SET independent_count=?, state_count=?, x_count=?,"
            " corroboration=?, confirm_label=?, region_count=? WHERE id=?",
            (corr["independent_count"], corr["state_count"], corr["x_count"],
             corr["corroboration"], corr["confirm_label"], corr["region_count"], keep_id),
        )
        await db.commit()
        merged += 1

    return merged


async def checkpoint(db: Database) -> None:
    await db.run(lambda conn: conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"))
